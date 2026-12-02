from pathlib import Path

import pandas as pd
import pytest

from claims import rules  # noqa: F401  (registers the rules)
from claims.checker import update_state
from claims.registry import RULES, load_payer

PAYERS_DIR = Path(__file__).resolve().parents[1] / "payers"
T = pd.Timestamp
DAYS = [[None, 30], [T("2026-08-01"), 45]]


def make_claim(**kw):
    claim = {
        "claim_id": "C1", "payer": "PY01", "patient_id": "PT1", "service_code": "T1019",
        "date_of_service": T("2026-09-10"), "submitted_date": T("2026-09-15"),
        "units": 4, "auth_id": "A1", "frequency_code": 1,
    }
    claim.update(kw)
    return claim


def make_state(**kw):
    state = {
        "seen": set(),
        "auths": {"A1": {"patient_id": "PT1", "payer_id": "PY01", "service_code": "T1019",
                         "start_date": T("2026-09-01"), "end_date": T("2026-11-30")}},
        "auth_remaining": {"A1": 10},
        "evv_minutes": {("PT1", "T1019", T("2026-09-10")): 60},
        "paid_units": {},
        "daily_units": {},
        "paid_days": {},
    }
    state.update(kw)
    return state


def run(name, claim, state=None, settings=None):
    return RULES[name](claim, settings or {}, state or make_state())


def test_py01_loads():
    names = [n for n, _ in load_payer(PAYERS_DIR / "PY01.yaml")]
    assert names == ["duplicate", "auth_required", "auth_valid", "timely_filing",
                     "evv_required", "evv_units", "auth_balance"]


# duplicate
def test_duplicate():
    seen = {("PT1", "T1019", T("2026-09-10"), "PY01")}
    assert run("duplicate", make_claim(), make_state(seen=seen)) == "D05"
    assert run("duplicate", make_claim(frequency_code=7), make_state(seen=seen)) is None
    assert run("duplicate", make_claim(date_of_service=T("2026-09-11")), make_state(seen=seen)) is None
    assert run("duplicate", make_claim()) is None


# auth_required
@pytest.mark.parametrize("auth_id", [None, float("nan")])
def test_auth_required_missing(auth_id):
    assert run("auth_required", make_claim(auth_id=auth_id)) == "D07"


def test_auth_required_present():
    assert run("auth_required", make_claim()) is None


# auth_valid
@pytest.mark.parametrize("kw", [
    {"auth_id": "NOPE"}, {"patient_id": "PT2"}, {"service_code": "T1005"}, {"payer": "PY02"},
    {"date_of_service": T("2026-08-31")}, {"date_of_service": T("2026-12-01")},
])
def test_auth_valid_denies(kw):
    assert run("auth_valid", make_claim(**kw)) == "D08"


@pytest.mark.parametrize("kw", [
    {}, {"date_of_service": T("2026-09-01")}, {"date_of_service": T("2026-11-30")}, {"auth_id": None},
])
def test_auth_valid_passes(kw):
    assert run("auth_valid", make_claim(**kw)) is None


# timely_filing
@pytest.mark.parametrize("dos,submitted,expected", [
    ("2026-07-31", "2026-08-30", None),   # 30 days, 30-day limit
    ("2026-07-31", "2026-08-31", "D03"),  # 31 days
    ("2026-08-01", "2026-09-15", None),   # 45 days, 45-day limit from 1 Aug
    ("2026-08-01", "2026-09-16", "D03"),  # 46 days
    ("2025-01-01", "2025-01-31", None),   # before every start date: earliest value (30)
    ("2025-01-01", "2025-02-01", "D03"),
])
def test_timely_filing(dos, submitted, expected):
    claim = make_claim(date_of_service=T(dos), submitted_date=T(submitted))
    assert run("timely_filing", claim, settings={"days": DAYS}) == expected


# evv_required
def test_evv_required():
    assert run("evv_required", make_claim()) is None
    zero = make_state(evv_minutes={("PT1", "T1019", T("2026-09-10")): 0})
    assert run("evv_required", make_claim(), zero) == "D01"  # 0 verified minutes counts as no visit
    assert run("evv_required", make_claim(date_of_service=T("2026-09-11"))) == "D01"
    assert run("evv_required", make_claim(service_code="T1005")) == "D01"


# evv_units (eight_minute: 37 min -> 2 units, 38 min -> 3 units)
@pytest.mark.parametrize("minutes,units,expected", [
    (37, 2, None), (37, 3, "D09"), (38, 3, None), (38, 4, "D09"), (0, 5, None),
])
def test_evv_units(minutes, units, expected):
    state = make_state(evv_minutes={("PT1", "T1019", T("2026-09-10")): minutes})
    claim = make_claim(units=units)
    assert run("evv_units", claim, state, {"rounding": "eight_minute"}) == expected


# auth_balance
@pytest.mark.parametrize("kw,expected", [
    ({"units": 10}, None), ({"units": 11}, "D02"), ({"auth_id": None, "units": 99}, None),
    ({"auth_id": "NOPE", "units": 99}, None),
])
def test_auth_balance(kw, expected):
    assert run("auth_balance", make_claim(**kw)) == expected


def test_auth_balance_replacement_credits_paid_original():
    state = make_state(auth_remaining={"A1": 2}, paid_units={"C0": ("A1", 8)})
    replacement = make_claim(units=8, frequency_code=7, original_claim_id="C0")
    assert run("auth_balance", replacement, state) is None           # 2 + 8 available
    assert run("auth_balance", make_claim(units=8, original_claim_id="C0"), state) == "D02"  # freq 1: no credit
    other_auth = make_state(auth_remaining={"A1": 2}, paid_units={"C0": ("A2", 8)})
    assert run("auth_balance", replacement, other_auth) == "D02"


# checker.update_state
def test_update_state_paid_and_replacement():
    state = make_state()
    original = make_claim(claim_id="C0", units=8)
    update_state(original, "paid", state)
    assert state["auth_remaining"]["A1"] == 2
    assert ("PT1", "T1019", T("2026-09-10"), "PY01") in state["seen"]
    replacement = make_claim(claim_id="C2", units=8, frequency_code=7, original_claim_id="C0")
    update_state(replacement, "paid", state)
    assert state["auth_remaining"]["A1"] == 2  # original's 8 given back, replacement's 8 taken
    assert state["paid_units"] == {"C2": ("A1", 8)}
    day = ("PY01", "PT1", T("2026-09-10"))
    assert state["daily_units"] == {day: 8}  # original's 8 taken off, replacement's 8 added
    assert state["paid_days"] == {"C2": (day, 8)}


def test_update_state_daily_units_across_services_and_without_auth():
    state = make_state()
    update_state(make_claim(claim_id="C0", units=8), "paid", state)
    update_state(make_claim(claim_id="C1", units=6, service_code="S5125", auth_id=None), "paid", state)
    assert state["daily_units"] == {("PY01", "PT1", T("2026-09-10")): 14}


def test_update_state_denied_only_marks_seen():
    state = make_state()
    update_state(make_claim(), "denied", state)
    assert state["auth_remaining"]["A1"] == 10 and state["paid_units"] == {}
    assert state["daily_units"] == {} and state["paid_days"] == {}
    assert len(state["seen"]) == 1


# PY02 / PY03 rules
MODIFIER = {"service_code": "T1019", "weekday": "U2",
            "weekend": [[None, "U2"], [T("2026-09-01"), "U3"]]}


@pytest.mark.parametrize("dos, mod, expected", [
    ("2026-09-10", "U2", None),    # Thursday
    ("2026-09-10", "U3", "D04"),
    ("2026-09-10", None, "D04"),
    ("2026-09-12", "U3", None),    # Saturday, after 1 Sep
    ("2026-09-13", "U2", "D04"),   # Sunday, after 1 Sep
    ("2026-08-29", "U2", None),    # Saturday, before 1 Sep: still U2
    ("2026-08-29", "U3", "D04"),
])
def test_modifier(dos, mod, expected):
    claim = make_claim(date_of_service=T(dos), modifier=mod)
    assert run("modifier", claim, settings=MODIFIER) == expected


def test_modifier_ignores_other_services():
    claim = make_claim(service_code="S5125", modifier=None)
    assert run("modifier", claim, settings=MODIFIER) is None


@pytest.mark.parametrize("paid, units, expected", [(0, 32, None), (0, 33, "D06"),
                                                   (24, 8, None), (24, 9, "D06")])
def test_daily_max(paid, units, expected):
    state = make_state(daily_units={("PY01", "PT1", T("2026-09-10")): paid})
    assert run("daily_max", make_claim(units=units), state, {"units": 32}) == expected


def test_daily_max_other_payer_or_day_not_counted():
    state = make_state(daily_units={("PY02", "PT1", T("2026-09-10")): 30,
                                    ("PY01", "PT1", T("2026-09-11")): 30})
    assert run("daily_max", make_claim(units=8), state, {"units": 32}) is None


def test_daily_max_replacement_credits_paid_original():
    day = ("PY01", "PT1", T("2026-09-10"))
    state = make_state(daily_units={day: 30}, paid_days={"C0": (day, 10)})
    replacement = make_claim(units=12, frequency_code=7, original_claim_id="C0")
    assert run("daily_max", replacement, state, {"units": 32}) is None   # 30 - 10 + 12
    assert run("daily_max", make_claim(units=12, original_claim_id="C0"), state,
               {"units": 32}) == "D06"                                    # freq 1: no credit


MULTIPLE = {"multiple": [[None, 1], [T("2026-07-01"), 4]]}


@pytest.mark.parametrize("dos, units, expected", [
    ("2026-06-30", 6, None), ("2026-07-01", 6, "D10"),
    ("2026-07-01", 8, None), ("2026-09-10", 0, None),
])
def test_unit_multiple(dos, units, expected):
    claim = make_claim(date_of_service=T(dos), units=units)
    assert run("unit_multiple", claim, settings=MULTIPLE) == expected


@pytest.mark.parametrize("payer", ["PY02", "PY03"])
def test_new_payers_load(payer):
    assert load_payer(PAYERS_DIR / f"{payer}.yaml")
