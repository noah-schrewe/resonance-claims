"""Load and normalise the four input CSVs.

Every column is read as a string first, then cleaned explicitly, so any value
we haven't seen before raises an error instead of being guessed at.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from claims.registry import load_aliases

DATA_DIR = Path(__file__).resolve().parents[1] / "data"

PAYERS_DIR = Path(__file__).resolve().parents[1] / "payers"

OPTIONAL_CLAIM_COLS = ["auth_id", "original_claim_id", "denial_code", "remark"]


def _read(name: str, data_dir: Path | None = None) -> pd.DataFrame:
    path = Path(data_dir or DATA_DIR) / f"{name}.csv"
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def normalise_payer(s: pd.Series, aliases: dict[str, str]) -> pd.Series:
    out = s.str.strip().str.upper().map(aliases)
    unknown = s[out.isna()].unique()
    if len(unknown):
        raise ValueError(f"Unmapped payer values: {list(unknown)}")
    return out


def parse_dates(s: pd.Series) -> pd.Series:
    """Parse a column that mixes YYYY-MM-DD and MM/DD/YYYY."""
    s = s.str.strip()
    out = pd.to_datetime(s, format="%Y-%m-%d", errors="coerce")
    out = out.fillna(pd.to_datetime(s, format="%m/%d/%Y", errors="coerce"))
    bad = s[out.isna()].unique()
    if len(bad):
        raise ValueError(f"Unparseable dates: {list(bad)[:10]}")
    return out


def parse_datetimes(s: pd.Series, fmt: str = "%Y-%m-%d %H:%M") -> pd.Series:
    return pd.to_datetime(s.str.strip(), format=fmt)  # raises on any mismatch


def clean_code(s: pd.Series, upper: bool = False) -> pd.Series:
    """Strip whitespace (optionally upper-case). Blank becomes missing (check with isna)."""
    s = s.str.strip()
    if upper:
        s = s.str.upper()
    return s.where(s != "", None)


def _dedupe(df: pd.DataFrame, id_col: str) -> pd.DataFrame:
    df = df.drop_duplicates().reset_index(drop=True)
    dup_ids = df.loc[df[id_col].duplicated(), id_col].unique()
    if len(dup_ids):
        raise ValueError(f"{id_col} repeated with differing rows: {list(dup_ids)[:10]}")
    return df


def _normalise_claims(df: pd.DataFrame, payers_dir: Path | None = None) -> pd.DataFrame:
    df = df.copy()
    df["payer"] = normalise_payer(df["payer"], load_aliases(payers_dir or PAYERS_DIR))
    df["patient_id"] = clean_code(df["patient_id"])
    df["service_code"] = clean_code(df["service_code"], upper=True)
    df["modifier"] = clean_code(df["modifier"], upper=True)
    for col in OPTIONAL_CLAIM_COLS:
        if col in df:
            df[col] = clean_code(df[col])
    df["date_of_service"] = parse_dates(df["date_of_service"])
    df["submitted_date"] = parse_dates(df["submitted_date"])
    df["units"] = df["units"].astype(int)
    df["frequency_code"] = df["frequency_code"].str.strip().astype(int)
    df["billed_amount"] = df["billed_amount"].astype(float)
    if "status" in df:
        df["status"] = df["status"].str.strip().str.lower()
    if "paid_amount" in df:
        df["paid_amount"] = df["paid_amount"].astype(float)
    return _dedupe(df, "claim_id")


def load_claims_history(data_dir: Path | None = None, payers_dir: Path | None = None) -> pd.DataFrame:
    return _normalise_claims(_read("claims_history", data_dir), payers_dir)


def load_claims_to_check(data_dir: Path | None = None, payers_dir: Path | None = None) -> pd.DataFrame:
    return _normalise_claims(_read("claims_to_check", data_dir), payers_dir)


def load_authorizations(data_dir: Path | None = None, payers_dir: Path | None = None) -> pd.DataFrame:
    df = _read("authorizations", data_dir)
    df["payer_id"] = normalise_payer(df["payer_id"], load_aliases(payers_dir or PAYERS_DIR))
    df["auth_id"] = clean_code(df["auth_id"])
    df["patient_id"] = clean_code(df["patient_id"])
    df["service_code"] = clean_code(df["service_code"], upper=True)
    df["start_date"] = parse_dates(df["start_date"])
    df["end_date"] = parse_dates(df["end_date"])
    df["units_authorized"] = df["units_authorized"].astype(int)
    return _dedupe(df, "auth_id")


def load_evv(data_dir: Path | None = None) -> pd.DataFrame:
    df = _read("evv_visits", data_dir)
    df["patient_id"] = clean_code(df["patient_id"])
    df["service_code"] = clean_code(df["service_code"], upper=True)
    df["clock_in"] = parse_datetimes(df["clock_in"])
    df["clock_out"] = parse_datetimes(df["clock_out"])
    df["verification_status"] = df["verification_status"].str.strip().str.lower()
    return _dedupe(df, "visit_id")


def load_all(data_dir: Path | None = None, payers_dir: Path | None = None) -> dict[str, pd.DataFrame]:
    return {
        "history": load_claims_history(data_dir, payers_dir),
        "to_check": load_claims_to_check(data_dir, payers_dir),
        "auths": load_authorizations(data_dir, payers_dir),
        "evv": load_evv(data_dir),
    }


def build_state(data: dict[str, pd.DataFrame]) -> dict:
    """Build the lookups rules read, from the load_all() dict.

    seen, auth_remaining and paid_units start fresh; the checker updates them
    with checker.update_state() as it replays claims in submitted order.
    paid_units maps a paid claim_id to (auth_id, units) so a paid replacement
    (frequency 7) can credit back its original's units instead of counting twice;
    daily_units/paid_days do the same for the patient's daily paid total.
    """
    auths = data["auths"].set_index("auth_id")
    evv = data["evv"]
    evv = evv[evv["verification_status"] == "verified"]
    minutes = (evv["clock_out"] - evv["clock_in"]).dt.total_seconds() // 60
    evv_minutes = (
        minutes.groupby([evv["patient_id"], evv["service_code"], evv["clock_in"].dt.normalize()])
        .sum().astype(int).to_dict()
    )
    return {
        "seen": set(),
        "auths": auths[["patient_id", "payer_id", "service_code", "start_date", "end_date"]]
        .to_dict("index"),
        "auth_remaining": auths["units_authorized"].to_dict(),
        "evv_minutes": evv_minutes,
        "paid_units": {},
        "daily_units": {},
        "paid_days": {},
    }
