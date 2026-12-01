"""Score the checker against history and write predictions for the to-check claims.

score              match rates, per-code precision/recall, confusion table and mismatches
write_predictions  the to-check claims filled in like history (status, paid_amount, denial_code, remark)

Both take checker.run()'s output. Claims whose payer has no rules yet ("no_rules")
are left out of both.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

PAID = "paid"  # stands in for "no denial code" in the code tables
SUMMARY_COLUMNS = ["claims", "status_match_rate", "match_rate"]


def _label(status: pd.Series, code: pd.Series) -> pd.Series:
    """One outcome label per claim: the denial code, or "paid"."""
    return code.where(status == "denied", PAID).fillna(PAID)


def score(results: pd.DataFrame, history: pd.DataFrame | None = None) -> dict[str, pd.DataFrame]:
    """How well the checker's predictions match the real history outcomes.

    Only history claims whose payer has rules are scored. A claim matches when the
    status and the denial code both match (no code on either side counts as equal).
    With nothing to score, every table is empty and summary's ALL row has 0 claims.
    Returns a dict of DataFrames:

        summary     per payer and ALL: claims, status_match_rate, match_rate
        by_code     per outcome (each code, and "paid"): actual, predicted, hits, precision, recall
        confusion   predicted outcome (rows) vs actual outcome (columns), with totals
        mismatches  scored rows that don't match, with the history claim's columns if given
    """
    scored = results[(results["source"] == "history")
                     & (results["pred_status"] != "no_rules")].copy()
    scored["pred"] = _label(scored["pred_status"], scored["pred_code"])
    scored["actual"] = _label(scored["actual_status"], scored["actual_code"])
    scored["status_match"] = scored["pred_status"] == scored["actual_status"]
    scored["match"] = scored["status_match"] & (scored["pred"] == scored["actual"])

    def rates(df):
        return pd.Series({"claims": len(df),
                          "status_match_rate": df["status_match"].mean(),
                          "match_rate": df["match"].mean()})

    summary = pd.DataFrame([rates(df) for _, df in scored.groupby("payer")],
                           index=sorted(scored["payer"].unique()), columns=SUMMARY_COLUMNS)
    summary.loc["ALL"] = rates(scored)
    summary["claims"] = summary["claims"].astype(int)
    summary.index.name = "payer"

    labels = sorted(set(scored["pred"]) | set(scored["actual"]))
    by_code = pd.DataFrame({
        "actual": [(scored["actual"] == c).sum() for c in labels],
        "predicted": [(scored["pred"] == c).sum() for c in labels],
        "hits": [((scored["actual"] == c) & scored["match"]).sum() for c in labels],
    }, index=pd.Index(labels, name="code"))
    by_code["precision"] = by_code["hits"] / by_code["predicted"].where(by_code["predicted"] > 0)
    by_code["recall"] = by_code["hits"] / by_code["actual"].where(by_code["actual"] > 0)

    confusion = pd.crosstab(scored["pred"], scored["actual"], margins=True, margins_name="total")

    mismatches = scored.loc[~scored["match"],
                            ["claim_id", "payer", "pred_status", "pred_code",
                             "actual_status", "actual_code"]]
    if history is not None:
        extra = history.drop(columns=["payer", "status", "denial_code"], errors="ignore")
        mismatches = mismatches.merge(extra, on="claim_id", how="left")
    mismatches = mismatches.reset_index(drop=True)

    return {"summary": summary, "by_code": by_code,
            "confusion": confusion, "mismatches": mismatches}


def _common_remarks(history: pd.DataFrame, keys: list[str]) -> dict:
    """Most common remark in history per `keys` value (ties broken alphabetically)."""
    denied = history.dropna(subset=keys + ["remark"])
    counts = denied.groupby(keys + ["remark"]).size().reset_index(name="n")
    counts = counts.sort_values(keys + ["n", "remark"],
                                ascending=[True] * len(keys) + [False, True])
    return counts.drop_duplicates(keys).set_index(keys)["remark"].to_dict()


def _remarks(claims: pd.DataFrame, history: pd.DataFrame) -> pd.Series:
    """A remark per claim's denial_code: history's most common for that payer and
    code, else the most common for the code across all payers."""
    by_code = _common_remarks(history, ["denial_code"])
    if "payer" not in claims or "payer" not in history:
        return claims["denial_code"].map(by_code)
    by_payer = _common_remarks(history, ["payer", "denial_code"])
    return pd.Series([by_payer.get((payer, code), by_code.get(code))
                      for payer, code in zip(claims["payer"], claims["denial_code"])],
                     index=claims.index, dtype=object)


def write_predictions(results: pd.DataFrame, to_check: pd.DataFrame, history: pd.DataFrame,
                      path: str | Path | None = None) -> pd.DataFrame:
    """The to-check claims with status, paid_amount, denial_code and remark filled in.

    Paid claims are paid their billed amount; denied claims 0, with the remark
    history most often gives for that payer and code (or for the code alone).
    Claims whose payer has no rules are left out. Columns follow history's order;
    rows follow to_check's. If `path` is given, also writes a CSV there.
    Raises ValueError if a to-check claim has no result row.
    """
    preds = results.loc[results["source"] == "check", ["claim_id", "pred_status", "pred_code"]]
    out = to_check.merge(preds, on="claim_id", how="left", validate="one_to_one")
    missing = out.loc[out["pred_status"].isna(), "claim_id"]
    if len(missing):
        raise ValueError(f"to-check claims with no result: {sorted(missing)[:10]}")
    out = out[out["pred_status"] != "no_rules"].reset_index(drop=True)

    paid = out["pred_status"] == "paid"
    denied = out["pred_status"] == "denied"
    out["status"] = out["pred_status"]
    out["paid_amount"] = out["billed_amount"].where(paid, 0.0)
    out["denial_code"] = out["pred_code"].where(denied)
    out["remark"] = _remarks(out, history).where(denied)
    out = out.astype({"denial_code": object, "remark": object})
    out[["denial_code", "remark"]] = out[["denial_code", "remark"]].where(
        out[["denial_code", "remark"]].notna(), None)

    columns = [c for c in history.columns if c in out.columns]
    out = out[columns]
    if path is not None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        out.to_csv(path, index=False, date_format="%Y-%m-%d")
    return out
