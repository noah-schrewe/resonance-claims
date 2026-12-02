from pathlib import Path

import pandas as pd
import pytest

from claims.registry import RULES, in_force, load_aliases, load_payer, load_payers, rule

PAYERS_DIR = Path(__file__).resolve().parents[1] / "payers"


@pytest.fixture
def dummy_rules():
    for name in ["r_bare", "r_dated", "r_round"]:
        rule(name)(lambda claim, settings, state: None)
    yield
    for name in ["r_bare", "r_dated", "r_round"]:
        RULES.pop(name, None)


def write(tmp_path, body):
    p = tmp_path / "PYX.yaml"
    p.write_text(body)
    return p


def test_load_payer_entries(tmp_path, dummy_rules):
    p = write(tmp_path, """
payer_id: PYX
rules:
  - r_bare
  - r_dated: {days: [[2026-08-01, 45], [2026-01-01, 30]]}
  - r_round: {rounding: eight_minute}
""")
    entries = load_payer(p)
    assert [n for n, _ in entries] == ["r_bare", "r_dated", "r_round"]
    assert entries[0] == ("r_bare", {})
    days = entries[1][1]["days"]
    assert days == [[pd.Timestamp("2026-01-01"), 30], [pd.Timestamp("2026-08-01"), 45]]  # sorted
    assert entries[2][1] == {"rounding": "eight_minute"}


def test_in_force_with_loaded_schedule(tmp_path, dummy_rules):
    p = write(tmp_path, "payer_id: PYX\nrules:\n  - r_dated: {days: [[2026-01-01, 30], [2026-08-01, 45]]}\n")
    days = load_payer(p)[0][1]["days"]
    assert in_force(days, pd.Timestamp("2026-07-31")) == 30
    assert in_force(days, pd.Timestamp("2026-08-01")) == 45
    assert in_force(7, pd.Timestamp("2026-08-01")) == 7


def test_in_force_open_start_and_early_dates(tmp_path, dummy_rules):
    p = write(tmp_path, "payer_id: PYX\nrules:\n  - r_dated: {days: [[2026-08-01, 45], [null, 30]]}\n")
    days = load_payer(p)[0][1]["days"]
    assert days == [[None, 30], [pd.Timestamp("2026-08-01"), 45]]
    assert in_force(days, pd.Timestamp("2020-01-01")) == 30
    assert in_force(days, pd.Timestamp("2026-08-01")) == 45


def test_in_force_before_first_start_uses_earliest():
    days = [[pd.Timestamp("2026-01-01"), 30], [pd.Timestamp("2026-08-01"), 45]]
    assert in_force(days, pd.Timestamp("2025-01-01")) == 30


def test_two_open_starts_raise(tmp_path, dummy_rules):
    with pytest.raises(ValueError, match="without a start date"):
        load_payer(write(tmp_path, "payer_id: PYX\nrules:\n  - r_dated: {days: [[null, 30], [null, 45]]}\n"))


def test_dated_rounding_loads(tmp_path, dummy_rules):
    p = write(tmp_path, "payer_id: PYX\nrules:\n  - r_round: {rounding: [[null, floor], [2026-09-01, eight_minute]]}\n")
    rounding = load_payer(p)[0][1]["rounding"]
    assert in_force(rounding, pd.Timestamp("2026-09-01")) == "eight_minute"


def test_unknown_dated_rounding_raises(tmp_path, dummy_rules):
    with pytest.raises(ValueError, match="unknown rounding 'eight_minutes'"):
        load_payer(write(tmp_path, "payer_id: PYX\nrules:\n  - r_round: {rounding: [[null, floor], [2026-09-01, eight_minutes]]}\n"))


def test_unknown_rule_raises(tmp_path):
    with pytest.raises(ValueError, match="unknown rule"):
        load_payer(write(tmp_path, "payer_id: PYX\nrules: [no_such_rule]\n"))


def test_unknown_rounding_raises(tmp_path, dummy_rules):
    with pytest.raises(ValueError, match="unknown rounding"):
        load_payer(write(tmp_path, "payer_id: PYX\nrules:\n  - r_round: {rounding: eight_minutes}\n"))


def test_stub_payer_has_no_rules(tmp_path):
    assert load_payer(write(tmp_path, "payer_id: PYX\naliases: [X]\n")) == []


def test_load_aliases_real_payers():
    aliases = load_aliases(PAYERS_DIR)
    assert set(aliases.values()) == {"PY01", "PY02", "PY03"}
    assert aliases["NORTHWIND HP"] == "PY01"
    assert aliases["HARBOR MEDICAID"] == "PY02"
    assert aliases["SUMMIT CARE PARTNERS"] == "PY03"
    assert len(aliases) == 9


def test_conflicting_alias_raises(tmp_path):
    (tmp_path / "A.yaml").write_text("payer_id: PY01\naliases: [Same Name]\n")
    (tmp_path / "B.yaml").write_text("payer_id: PY02\naliases: [same name]\n")
    with pytest.raises(ValueError, match="maps to both"):
        load_aliases(tmp_path)


def test_duplicate_payer_id_uses_first_yaml(tmp_path):
    (tmp_path / "A.yaml").write_text("payer_id: PY01\naliases: [First]\nrules: [duplicate]\n")
    (tmp_path / "B.yaml").write_text("payer_id: PY01\naliases: [Second]\nrules: [auth_required]\n")
    assert load_payers(tmp_path) == {"PY01": [("duplicate", {})]}
    assert load_aliases(tmp_path) == {"PY01": "PY01", "FIRST": "PY01"}
