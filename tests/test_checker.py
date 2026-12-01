import pandas as pd
import pytest

from claims.checker import check_claim, run
from tests.test_rules import make_claim, make_state

T = pd.Timestamp
RULES = [("duplicate", {}), ("auth_required", {}), ("auth_valid", {}), ("auth_balance", {})]
PAYERS = {"PY01": RULES}


def frame(*claims, **cols):
    df = pd.DataFrame(list(claims))
    for col, values in cols.items():
        df[col] = values
    return df


def empty():
    return frame(make_claim()).iloc[:0]


def by_id(results):
    return results.set_index("claim_id")


# check_claim
def test_check_claim_first_code_wins():
    claim = make_claim(auth_id=None, units=99)  # D07 and (if it ran) D02
    assert check_claim(claim, RULES, make_state()) == ("denied", "D07")


def test_check_claim_paid_when_no_rule_fires():
    assert check_claim(make_claim(), RULES, make_state()) == ("paid", None)


def test_check_claim_does_not_change_state():
    state = make_state()
    check_claim(make_claim(), RULES, state)
    assert state == make_state()


# run
def test_run_later_duplicate_denied_d05():
    first = make_claim(claim_id="C1", submitted_date=T("2026-09-15"))
    dup = make_claim(claim_id="C2", submitted_date=T("2026-09-20"))
    out = by_id(run(frame(first, status=["paid"]), frame(dup), PAYERS, make_state()))
    assert out.loc["C2", "pred_code"] == "D05"
    assert out.loc["C1", "pred_status"] == "paid"


def test_run_paid_replacement_credits_original():
    state = make_state(auth_remaining={"A1": 10})
    original = make_claim(claim_id="C1", units=8, submitted_date=T("2026-09-15"))
    replacement = make_claim(claim_id="C2", units=8, frequency_code=7, original_claim_id="C1",
                             submitted_date=T("2026-09-20"))
    out = by_id(run(frame(original, status=["paid"]), frame(replacement), PAYERS, state))
    assert out.loc["C2", "pred_status"] == "paid"  # 2 left + 8 credited back
    assert state["auth_remaining"]["A1"] == 2
    assert state["paid_units"] == {"C2": ("A1", 8)}


def test_run_history_uses_real_status():
    state = make_state(auth_remaining={"A1": 10})
    denied = make_claim(claim_id="C1", units=8)  # predicted paid, really denied
    out = by_id(run(frame(denied, status=["denied"], denial_code=["D09"]),
                    empty(), PAYERS, state))
    assert out.loc["C1", "pred_status"] == "paid"
    assert out.loc["C1", "actual_code"] == "D09"
    assert state["auth_remaining"]["A1"] == 10  # real outcome: nothing deducted


def test_run_unknown_payer_is_no_rules_but_seen():
    state = make_state()
    claim = make_claim(payer="PY09")
    out = by_id(run(empty(), frame(claim), PAYERS, state))
    assert out.loc["C1", "pred_status"] == "no_rules"
    assert out.loc["C1", "actual_status"] is None
    assert ("PT1", "T1019", T("2026-09-10"), "PY09") in state["seen"]


def test_run_missing_values_are_none_not_nan():
    # Each column mixes None with strings, which pandas would store as a str column with NaN
    paid = make_claim(claim_id="C1", status="paid", denial_code=None)
    denied = make_claim(claim_id="C2", patient_id="PT2", status="denied", denial_code="D02")
    check = make_claim(claim_id="C3", patient_id="PT3", payer="PY09")  # no_rules: pred_code None
    out = by_id(run(frame(paid, denied), frame(check), PAYERS, make_state()))
    assert out.loc["C2", "pred_code"] is not None
    assert out.loc["C3", "pred_code"] is None
    assert out.loc["C3", "actual_status"] is None
    assert out.loc["C1", "actual_code"] is None


def test_run_empty_has_result_columns():
    out = run(empty(), empty(), PAYERS, make_state())
    assert out.empty
    assert list(out.columns) == ["claim_id", "payer", "source", "pred_status", "pred_code",
                                 "actual_status", "actual_code"]


def test_run_claim_in_history_and_to_check_raises():
    with pytest.raises(ValueError, match="both history and to-check"):
        run(frame(make_claim(status="paid")), frame(make_claim()), PAYERS, make_state())
