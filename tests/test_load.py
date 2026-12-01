import pandas as pd
import pytest

from claims.load import build_state, clean_code, load_all, normalise_payer, parse_dates


@pytest.fixture(scope="module")
def data():
    return load_all()


def test_shapes(data):
    assert data["history"].shape == (3830, 17)
    assert data["to_check"].shape == (546, 13)
    assert data["auths"].shape == (780, 7)
    assert data["evv"].shape == (5076, 7)


@pytest.mark.parametrize("key,id_col", [("history", "claim_id"), ("to_check", "claim_id"),
                                        ("auths", "auth_id"), ("evv", "visit_id")])
def test_unique_ids(data, key, id_col):
    assert data[key][id_col].is_unique


@pytest.mark.parametrize("key", ["history", "to_check"])
def test_claims_clean(data, key):
    df = data[key]
    assert set(df["payer"]) == {"PY01", "PY02", "PY03"}
    assert set(df["service_code"]) == {"T1019", "T1005", "S5125"}
    assert set(df["modifier"].dropna()) <= {"U1", "U2", "U3"}
    for col in ["date_of_service", "submitted_date"]:
        assert pd.api.types.is_datetime64_any_dtype(df[col])
        assert df[col].notna().all()


def test_parse_dates_both_formats():
    out = parse_dates(pd.Series(["2026-09-13", "09/13/2026"]))
    assert (out == pd.Timestamp("2026-09-13")).all()


def test_parse_dates_rejects_garbage():
    with pytest.raises(ValueError):
        parse_dates(pd.Series(["13/45/2026"]))


def test_unknown_payer_raises():
    with pytest.raises(ValueError):
        normalise_payer(pd.Series(["Acme Health"]), {"PY01": "PY01"})


def test_clean_code():
    assert clean_code(pd.Series([" u2 "]), upper=True).iloc[0] == "U2"
    assert pd.isna(clean_code(pd.Series(["  "])).iloc[0])


def test_build_state():
    ts = pd.Timestamp
    evv = pd.DataFrame({
        "patient_id": ["PT1", "PT1", "PT1", "PT1"],
        "service_code": ["T1019"] * 4,
        "clock_in": [ts("2026-09-10 08:00"), ts("2026-09-10 14:00"),
                     ts("2026-09-10 23:30"), ts("2026-09-10 16:00")],
        "clock_out": [ts("2026-09-10 09:00"), ts("2026-09-10 14:20"),
                      ts("2026-09-11 00:40"), ts("2026-09-10 18:00")],
        "verification_status": ["verified", "verified", "verified", "manual_edit_pending"],
    })
    auths = pd.DataFrame({
        "auth_id": ["A1"], "patient_id": ["PT1"], "payer_id": ["PY01"], "service_code": ["T1019"],
        "start_date": [ts("2026-09-01")], "end_date": [ts("2026-11-30")], "units_authorized": [40],
    })
    state = build_state({"evv": evv, "auths": auths})
    # two same-day visits (60 + 20) plus one crossing midnight (70), counted on its clock-in day;
    # the unverified visit is ignored
    assert state["evv_minutes"] == {("PT1", "T1019", ts("2026-09-10")): 150}
    assert state["auths"]["A1"] == {"patient_id": "PT1", "payer_id": "PY01", "service_code": "T1019",
                                    "start_date": ts("2026-09-01"), "end_date": ts("2026-11-30")}
    assert state["auth_remaining"] == {"A1": 40}
    assert state["seen"] == set() and state["paid_units"] == {}
