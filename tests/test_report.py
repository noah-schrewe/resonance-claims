import pandas as pd
import pytest

from claims.checker import RESULT_COLUMNS
from claims.report import score, write_predictions

T = pd.Timestamp


def results(*rows):
    """rows: (claim_id, payer, source, pred_status, pred_code, actual_status, actual_code)."""
    return pd.DataFrame(list(rows), columns=RESULT_COLUMNS, dtype=object)


HISTORY_RESULTS = results(
    ("H1", "PY01", "history", "paid", None, "paid", None),        # match
    ("H2", "PY01", "history", "denied", "D03", "denied", "D03"),  # match
    ("H3", "PY01", "history", "denied", "D03", "denied", "D09"),  # status ok, wrong code
    ("H4", "PY01", "history", "paid", None, "denied", "D99"),     # wrong status
    ("H5", "PY02", "history", "no_rules", None, "denied", "D01"),  # not scored
    ("K1", "PY01", "check", "paid", None, None, None),            # not scored
)


# score
def test_score_summary_skips_check_and_no_rules():
    summary = score(HISTORY_RESULTS)["summary"]
    assert list(summary.index) == ["PY01", "ALL"]
    assert summary.loc["ALL", "claims"] == 4
    assert summary.loc["ALL", "status_match_rate"] == pytest.approx(0.75)
    assert summary.loc["ALL", "match_rate"] == pytest.approx(0.5)


def test_score_by_code_precision_recall():
    by_code = score(HISTORY_RESULTS)["by_code"]
    assert by_code.loc["D03"].tolist()[:3] == [1, 2, 1]
    assert by_code.loc["D03", "precision"] == pytest.approx(0.5)
    assert by_code.loc["D03", "recall"] == pytest.approx(1.0)
    assert pd.isna(by_code.loc["D99", "precision"])  # never predicted
    assert by_code.loc["D99", "recall"] == 0
    assert by_code.loc["paid", "precision"] == pytest.approx(0.5)


def test_score_confusion_and_mismatches():
    history = pd.DataFrame({"claim_id": ["H3", "H4"], "payer": ["PY01"] * 2,
                            "units": [4, 8], "status": ["denied"] * 2,
                            "denial_code": ["D09", "D99"]})
    out = score(HISTORY_RESULTS, history)
    assert out["confusion"].loc["paid", "D99"] == 1
    assert out["confusion"].loc["total", "total"] == 4
    mism = out["mismatches"]
    assert list(mism["claim_id"]) == ["H3", "H4"]
    assert list(mism["units"]) == [4, 8]


def test_score_nothing_to_score():
    out = score(results(("H5", "PY02", "history", "no_rules", None, "denied", "D01")))
    summary = out["summary"]
    assert list(summary.columns) == ["claims", "status_match_rate", "match_rate"]
    assert list(summary.index) == ["ALL"] and summary.loc["ALL", "claims"] == 0
    assert out["by_code"].empty and out["mismatches"].empty


def test_score_denied_without_code_is_not_a_match():
    out = score(results(("H1", "PY01", "history", "denied", None, "paid", None)))
    assert out["summary"].loc["ALL", "match_rate"] == 0
    assert out["by_code"].loc["paid", "hits"] == 0


# write_predictions
def make_history():
    return pd.DataFrame({
        "claim_id": ["H1", "H2", "H3", "H4"],
        "billed_amount": [10.0] * 4,
        "status": ["denied", "denied", "denied", "paid"],
        "paid_amount": [0.0, 0.0, 0.0, 10.0],
        "denial_code": ["D03", "D03", "D03", None],
        "remark": ["late B", "late A", "late B", None],
    })


def make_to_check():
    return pd.DataFrame({"claim_id": ["K2", "K1", "K3"],
                         "billed_amount": [20.0, 30.0, 40.0],
                         "submitted_date": [T("2026-11-01")] * 3})


CHECK_RESULTS = results(
    ("H1", "PY01", "history", "denied", "D03", "denied", "D03"),
    ("K1", "PY01", "check", "paid", None, None, None),
    ("K2", "PY01", "check", "denied", "D03", None, None),
    ("K3", "PY02", "check", "no_rules", None, None, None),
)


def test_write_predictions_fills_like_history():
    out = write_predictions(CHECK_RESULTS, make_to_check(), make_history()).set_index("claim_id")
    assert out.loc["K1", ["status", "paid_amount"]].tolist() == ["paid", 30.0]
    assert out.loc["K1", "denial_code"] is None and out.loc["K1", "remark"] is None
    assert out.loc["K2"].tolist() == [20.0, "denied", 0.0, "D03", "late B"]  # most common remark
    assert "K3" not in out.index  # no_rules left out


def test_write_predictions_keeps_order_and_history_columns():
    out = write_predictions(CHECK_RESULTS, make_to_check(), make_history())
    assert list(out["claim_id"]) == ["K2", "K1"]
    assert list(out.columns) == list(make_history().columns)


def test_write_predictions_remark_tie_is_alphabetical():
    history = make_history()
    history.loc[2, "remark"] = "late A"
    history.loc[0, "remark"] = "late C"
    history = pd.concat([history, history.iloc[[0]]], ignore_index=True)  # late C x2, late A x2
    out = write_predictions(CHECK_RESULTS, make_to_check(), history).set_index("claim_id")
    assert out.loc["K2", "remark"] == "late A"


def test_write_predictions_writes_csv(tmp_path):
    to_check = make_to_check()
    history = make_history().assign(submitted_date=T("2026-10-01"))
    path = tmp_path / "out" / "predictions.csv"
    write_predictions(CHECK_RESULTS, to_check, history, path)
    written = pd.read_csv(path, dtype=str, keep_default_na=False)
    assert list(written["claim_id"]) == ["K2", "K1"]
    assert written.loc[0, "submitted_date"] == "2026-11-01"
    assert written.loc[1, "denial_code"] == "" and written.loc[1, "remark"] == ""


def test_write_predictions_raises_on_claim_without_result():
    partial = CHECK_RESULTS[CHECK_RESULTS["claim_id"] != "K1"]
    with pytest.raises(ValueError, match="K1"):
        write_predictions(partial, make_to_check(), make_history())


def test_write_predictions_remark_prefers_payer():
    history = make_history().assign(payer=["PY03", "PY01", "PY01", "PY01"])
    history.loc[0, "remark"] = "amendment 3"  # late B x1 (PY03), late A + late B (PY01)
    history = pd.concat([history, history.iloc[[0]]], ignore_index=True)  # overall mode: amendment 3
    to_check = make_to_check().assign(payer=["PY01", "PY01", "PY02"])
    out = write_predictions(CHECK_RESULTS, to_check, history).set_index("claim_id")
    assert out.loc["K2", "remark"] == "late A"  # PY01's own tie, alphabetical
    to_check["payer"] = "PY02"  # no PY02 history: falls back to the code-wide mode
    out = write_predictions(CHECK_RESULTS, to_check, history).set_index("claim_id")
    assert out.loc["K2", "remark"] == "amendment 3"
