import json
import os
from types import SimpleNamespace

import pytest
import yaml

from claims import author
from claims.registry import RULES, load_payer

DRAFT = {
    "payer_id": "PY09",
    "aliases": ["Test Plan", "TEST HP"],
    "rules": [
        {"name": "duplicate", "settings_json": "{}", "code": "D05",
         "description": "duplicate", "source": "Duplicates are denied."},
        {"name": "timely_filing", "settings_json": '{"days": [[null, 30], ["2026-08-01", 45]]}',
         "code": "D03", "description": "filing limit", "source": "Within 30 days."},
        {"name": "evv_units", "settings_json": '{"rounding": "floor"}', "code": "D09",
         "description": "units vs EVV", "source": "Partial units are not billable."},
        {"name": "max_visits_per_week", "settings_json": '{"visits": 5}', "code": "D10",
         "description": "No more than 5 visits per week", "source": "Max 5 visits a week."},
    ],
}


class FakeClient:
    """Stands in for anthropic.Anthropic: returns DRAFT as the structured-output text."""

    def __init__(self, draft=DRAFT):
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))
        self.draft = draft

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(stop_reason="end_turn", stop_details=None,
                               content=[SimpleNamespace(type="text", text=json.dumps(self.draft))])


@pytest.fixture
def manuals(tmp_path):
    d = tmp_path / "manuals"
    d.mkdir()
    (d / "PY09_test_provider_manual.md").write_text("# Manual\nDuplicates are denied.")
    (d / "PY09_test_bulletin_2026-07.md").write_text("# Bulletin\n45 days from 1 Aug.")
    (d / "PY08_other_manual.md").write_text("# Other")
    (d / "notes.md").write_text("no payer prefix, ignored")
    return d


def test_catalogue_lists_every_rule_and_settings():
    cat = author.catalogue()
    for name in RULES:
        assert f"- {name}:" in cat
    assert "timely_filing" in cat and "Settings: days" in cat
    assert "eight_minute" in cat and "floor" in cat
    assert "Settings: service_code, weekday, weekend" in cat  # computed key in modifier


def test_group_manuals_by_payer_prefix(manuals):
    groups = author.group_manuals(manuals)
    assert set(groups) == {"PY08", "PY09"}
    assert [p.name for p in groups["PY09"]] == ["PY09_test_bulletin_2026-07.md",
                                                "PY09_test_provider_manual.md"]


def test_render_yaml_existing_and_new_rules(manuals):
    text, reused, new = author.render_yaml("PY09", DRAFT, author.group_manuals(manuals)["PY09"])
    assert reused == ["duplicate", "timely_filing", "evv_units"]
    assert new == ["max_visits_per_week"]
    assert "  - duplicate\n" in text
    assert "# NEW RULE (needs code): D10 - No more than 5 visits per week" in text
    cfg = yaml.safe_load(text)
    assert cfg["payer_id"] == "PY09" and cfg["aliases"] == ["Test Plan", "TEST HP"]
    assert cfg["rules"][1] == {"timely_filing": {"days": [[None, 30], [
        __import__("datetime").date(2026, 8, 1), 45]]}}


def test_rendered_yaml_loads_once_new_rules_removed(manuals, tmp_path):
    text, _, new = author.render_yaml("PY09", DRAFT, author.group_manuals(manuals)["PY09"])
    cfg = yaml.safe_load(text)
    cfg["rules"] = [r for r in cfg["rules"]
                    if (r if isinstance(r, str) else next(iter(r))) not in new]
    p = tmp_path / "PY09.yaml"
    p.write_text(yaml.safe_dump(cfg))
    assert [name for name, _ in load_payer(p)] == ["duplicate", "timely_filing", "evv_units"]


def test_name_not_in_registry_is_new_whatever_claude_says(manuals):
    draft = {**DRAFT, "rules": [{"name": "auth_valid", "settings_json": "{}", "code": "D08",
                                 "description": "", "source": ""}]}
    _, reused, new = author.render_yaml("PY09", draft, [])
    assert reused == ["auth_valid"] and new == []


def test_draft_all_writes_to_drafts_only(manuals, tmp_path):
    drafts = tmp_path / "drafts"
    client = FakeClient()
    summary = author.draft_all("py09", client=client, manuals_dir=manuals, drafts_dir=drafts)
    assert (drafts / "PY09.yaml").exists()
    assert list(drafts.iterdir()) == [drafts / "PY09.yaml"]
    assert "1 new: max_visits_per_week" in summary[0]
    # one call for the payer, with both of its documents in the prompt
    assert len(client.calls) == 1
    prompt = client.calls[0]["messages"][0]["content"]
    assert "PY09_test_provider_manual.md" in prompt and "PY09_test_bulletin_2026-07.md" in prompt
    assert "PY08_other_manual.md" not in prompt
    assert client.calls[0]["model"] == author.MODEL


def test_draft_all_skips_up_to_date_unless_forced(manuals, tmp_path):
    drafts = tmp_path / "drafts"
    client = FakeClient()
    author.draft_all("PY09", client=client, manuals_dir=manuals, drafts_dir=drafts)
    summary = author.draft_all("PY09", client=client, manuals_dir=manuals, drafts_dir=drafts)
    assert "skipped" in summary[0] and len(client.calls) == 1
    author.draft_all("PY09", force=True, client=client, manuals_dir=manuals, drafts_dir=drafts)
    assert len(client.calls) == 2
    # a manual edited after the draft makes it stale again
    manual = manuals / "PY09_test_provider_manual.md"
    later = (drafts / "PY09.yaml").stat().st_mtime + 10
    os.utime(manual, (later, later))
    author.draft_all("PY09", client=client, manuals_dir=manuals, drafts_dir=drafts)
    assert len(client.calls) == 3


def test_draft_all_unknown_payer(manuals, tmp_path):
    with pytest.raises(ValueError, match="No manuals for PY05"):
        author.draft_all("PY05", client=FakeClient(), manuals_dir=manuals, drafts_dir=tmp_path)


def test_refusal_raises(manuals, tmp_path):
    client = FakeClient()
    client.beta.messages.create = lambda **kw: SimpleNamespace(
        stop_reason="refusal", stop_details="x", content=[])
    summary = author.draft_all("PY09", client=client, manuals_dir=manuals, drafts_dir=tmp_path)
    assert summary[0].startswith("PY09: FAILED - RuntimeError") and "declined" in summary[0]
    assert not (tmp_path / "PY09.yaml").exists()


def test_missing_api_key(monkeypatch, tmp_path):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(author, "ROOT", tmp_path)  # no .env here
    with pytest.raises(RuntimeError, match="No API key"):
        author._api_key()


def test_api_key_from_dotenv(monkeypatch, tmp_path):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(author, "ROOT", tmp_path)
    (tmp_path / ".env").write_text("CLAUDE_API='sk-test'\n")
    assert author._api_key() == "sk-test"


def test_payer_id_comes_from_manuals_not_claude():
    text, _, _ = author.render_yaml("PY02", {**DRAFT, "payer_id": "Harbor: Medicaid"}, [])
    cfg = yaml.safe_load(text)
    assert cfg["payer_id"] == "PY02"
    assert "# WARNING: Claude gave payer_id 'Harbor: Medicaid'" in text
    text, _, _ = author.render_yaml("PY09", DRAFT, [])
    assert "WARNING" not in text


@pytest.mark.parametrize("settings_json", ["30", '"floor"', "[1, 2]", "{not json"])
def test_settings_that_are_not_an_object(settings_json):
    draft = {**DRAFT, "rules": [{"name": "timely_filing", "settings_json": settings_json,
                                 "code": "D03", "description": "", "source": ""}]}
    text, _, _ = author.render_yaml("PY09", draft, [])
    assert "# WARNING: settings were not a JSON object" in text
    assert "..." not in text
    assert yaml.safe_load(text)["rules"] == ["timely_filing"]


@pytest.mark.parametrize("raw, expected", [
    ("max_visits: weekly", "max_visits_weekly"),
    ("Max Visits Per Week", "max_visits_per_week"),
    ("#[odd]{}", "odd"),
    ("", "rule"),
    ("5_per_week", "rule_5_per_week"),
])
def test_unsafe_rule_names_are_renamed(raw, expected):
    draft = {**DRAFT, "rules": [{"name": raw, "settings_json": '{"visits": 5}',
                                 "code": "D10", "description": "d", "source": "s"}]}
    text, _, new = author.render_yaml("PY09", draft, [])
    assert new == [expected]
    assert yaml.safe_load(text)["rules"] == [{expected: {"visits": 5}}]
    assert "was not snake_case" in text


@pytest.mark.parametrize("settings_json, problem", [
    ("{}", "missing setting 'days'"),
    ('{"day": 60}', "missing setting 'days'"),
    ('{"days": 60, "grace": 5}', "unknown setting 'grace'"),
])
def test_settings_keys_checked_against_rule(settings_json, problem):
    draft = {**DRAFT, "rules": [{"name": "timely_filing", "settings_json": settings_json,
                                 "code": "D03", "description": "", "source": ""}]}
    text, _, _ = author.render_yaml("PY09", draft, [])
    assert f"# WARNING: timely_filing: {problem}" in text


def test_unknown_rounding_flagged():
    assert author.settings_problems("evv_units", {"rounding": "round_up"}) == [
        "unknown rounding 'round_up'"]


def test_good_settings_have_no_problems():
    import datetime
    assert author.settings_problems("duplicate", {}) == []
    assert author.settings_problems(
        "timely_filing", {"days": [[None, 30], [datetime.date(2026, 8, 1), 45]]}) == []
    assert author.settings_problems(
        "modifier", {"service_code": "T1019", "weekday": "U2", "weekend": "U3"}) == []
    text, _, _ = author.render_yaml("PY09", DRAFT, [])
    assert "# WARNING" not in text


def test_warnings_counted_in_summary(manuals, tmp_path):
    draft = {**DRAFT, "rules": [{"name": "timely_filing", "settings_json": "{}",
                                 "code": "D03", "description": "", "source": ""}]}
    summary = author.draft_all("PY09", client=FakeClient(draft), manuals_dir=manuals,
                               drafts_dir=tmp_path)
    assert "1 warning(s)" in summary[0]


def test_one_payer_failing_does_not_stop_the_others(manuals, tmp_path):
    good = FakeClient()
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        if "Payer: PY08" in kwargs["messages"][0]["content"]:
            return SimpleNamespace(stop_reason="end_turn", stop_details=None,
                                   content=[SimpleNamespace(type="text", text="{not json")])
        return good._create(**kwargs)

    good.beta.messages.create = create
    summary = author.draft_all(client=good, manuals_dir=manuals, drafts_dir=tmp_path)
    assert len(calls) == 2
    assert summary[0].startswith("PY08: FAILED - JSONDecodeError")
    assert summary[1].startswith("PY09: wrote")
    assert (tmp_path / "PY09.yaml").exists() and not (tmp_path / "PY08.yaml").exists()
