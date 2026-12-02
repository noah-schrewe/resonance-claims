"""AI rule-author: draft a payer YAML from the payer's manual and bulletins.

Drop markdown files into manuals/, named <payer_id>_<anything>.md (e.g.
PY02_harbor_bulletin_2026-08.md). draft_all groups them by payer_id and makes one
Claude call per payer, so a bulletin is read together with the manual it amends.

Claude gets the rule catalogue (every registered rule, its docstring and the
settings keys it reads, all built from code) and must prefer existing rules.
Anything no existing rule can express comes back as a new rule, which is written
into the YAML with a "# NEW RULE (needs code)" comment.

Drafts go to out/drafts/, never to payers/: copying a draft into payers/ is the
human approval step. The checker itself never calls Claude.
"""
from __future__ import annotations

import datetime as dt
import inspect
import json
import os
import re
from pathlib import Path

import anthropic
import yaml

from claims import rules as _rules  # noqa: F401  (registers every rule)
from claims.registry import ROUNDING, RULES, _rule_entries

ROOT = Path(__file__).resolve().parents[1]
MANUALS_DIR = ROOT / "manuals"
DRAFTS_DIR = ROOT / "out" / "drafts"
PAYERS_DIR = ROOT / "payers"
MODEL = "claude-sonnet-5-5"

_PAYER_ID = re.compile(r"^(PY\d+)_", re.IGNORECASE)
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RULE_NAME = re.compile(r"^[a-z][a-z0-9_]*$")

SCHEMA = {
    "type": "object",
    "properties": {
        "payer_id": {"type": "string"},
        "aliases": {"type": "array", "items": {"type": "string"}},
        "rules": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "settings_json": {"type": "string"},
                    "code": {"type": "string"},
                    "description": {"type": "string"},
                    "source": {"type": "string"},
                },
                "required": ["name", "settings_json", "code", "description", "source"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["payer_id", "aliases", "rules"],
    "additionalProperties": False,
}

SYSTEM = """You translate a US home care payer's provider manual (and any bulletins that amend it) \
into a YAML rule list for a claims checker. The checker runs the payer's rules in order and \
reports the first denial code, so list rules in the order the payer applies its denials \
(the same order as the example unless the manual says otherwise).

Rules:
- Prefer the existing rules in the catalogue. Use one whenever it can express the requirement, \
even if the manual words it differently.
- Only if no existing rule can express a requirement, add a new rule: a snake_case name not in the \
catalogue, the denial code it would produce, and a one-line description of what it checks.
- settings_json is a JSON object with the rule's settings, using exactly the setting keys the \
catalogue lists for that rule ("{}" for none). For a new rule, choose sensible setting keys.
- When a bulletin changes a value from a date of service onwards, use a dated setting: a list of \
[start_date, value] pairs, with null as the start of the original value, e.g. \
{"days": [[null, 30], ["2026-08-01", 45]]}. Dates are YYYY-MM-DD.
- Rounding settings must be one of the rounding names listed.
- source is the sentence from the documents the rule comes from, quoted exactly.
- Do not invent rules the documents do not support. If a requirement is too vague to encode \
(e.g. "other terms may apply"), leave it out.
- aliases are the names the payer goes by in the documents."""


def catalogue() -> str:
    """Every registered rule with its docstring and settings keys, plus the rounding names."""
    lines = []
    for name, fn in sorted(RULES.items()):
        doc = inspect.getdoc(fn) or ""
        keys = _settings_keys(inspect.getsource(fn))
        lines.append(f"- {name}: {doc.splitlines()[0] if doc else ''}  "
                     f"Settings: {', '.join(keys) if keys else 'none'}")
    lines.append(f"\nRounding names: {', '.join(sorted(ROUNDING))}")
    return "\n".join(lines)


def _settings_keys(source: str) -> list[str]:
    """Setting keys a rule reads: every quoted name inside settings[...], including
    computed ones like settings["weekend" if ... else "weekday"]."""
    keys = set()
    for expr in re.findall(r"settings\[([^\]]+)\]", source):
        keys.update(re.findall(r'"(\w+)"', expr))
    return sorted(keys)


def group_manuals(manuals_dir: Path = MANUALS_DIR) -> dict[str, list[Path]]:
    """Map payer_id -> its markdown files, from the <payer_id>_ file-name prefix."""
    groups: dict[str, list[Path]] = {}
    for path in sorted(Path(manuals_dir).glob("*.md")):
        m = _PAYER_ID.match(path.name)
        if m:
            groups.setdefault(m.group(1).upper(), []).append(path)
    return groups


def _example_yaml(payer_id: str, payers_dir: Path = PAYERS_DIR) -> str:
    """An existing payer YAML for another payer, as a format example (never the payer being drafted)."""
    for path in sorted(Path(payers_dir).glob("*.yaml")):
        if not path.name.upper().startswith(payer_id.upper()):
            return path.read_text()
    return ""


def _api_key() -> str:
    """ANTHROPIC_API_KEY from the environment, else from .env (ANTHROPIC_API_KEY or CLAUDE_API)."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    env = ROOT / ".env"
    if not key and env.exists():
        for line in env.read_text().splitlines():
            name, _, value = line.partition("=")
            if name.strip() in ("ANTHROPIC_API_KEY", "CLAUDE_API") and value.strip():
                key = value.strip().strip("'\"")
                break
    if not key:
        raise RuntimeError("No API key: set ANTHROPIC_API_KEY (or CLAUDE_API in .env).")
    return key


def call_claude(payer_id: str, files: list[Path], client=None) -> dict:
    """Ask Claude for the payer's rules; returns the parsed JSON (payer_id, aliases, rules)."""
    if client is None:
        import anthropic
        client = anthropic.Anthropic(api_key=_api_key())
    documents = "\n\n".join(f'<document name="{p.name}">\n{p.read_text()}\n</document>'
                            for p in files)
    prompt = (f"Payer: {payer_id}\n\n<rule_catalogue>\n{catalogue()}\n</rule_catalogue>\n\n"
              f"<example_yaml>\n{_example_yaml(payer_id)}\n</example_yaml>\n\n{documents}\n\n"
              f"Draft the rule list for {payer_id}.")
    response = client.beta.messages.create(
        model=MODEL,
        max_tokens=16000,
        system=SYSTEM,
        messages=[{"role": "user", "content": prompt}],
        output_config={"format": {"type": "json_schema", "schema": SCHEMA}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    if response.stop_reason == "refusal":
        raise RuntimeError(f"{payer_id}: Claude declined the request ({response.stop_details}).")
    if response.stop_reason == "max_tokens":
        raise RuntimeError(f"{payer_id}: response cut off at max_tokens.")
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)


def _dates(v):
    """Turn YYYY-MM-DD strings into dates, so they dump unquoted and load_payer reads them as dates."""
    if isinstance(v, str) and _ISO_DATE.match(v):
        return dt.date.fromisoformat(v)
    if isinstance(v, list):
        return [_dates(x) for x in v]
    if isinstance(v, dict):
        return {k: _dates(x) for k, x in v.items()}
    return v


def _flow(v) -> str:
    return yaml.safe_dump(v, default_flow_style=True, sort_keys=False, width=10_000).strip()


def _comment(text: str) -> str:
    return " ".join(str(text).split())


def _rule_name(raw: str) -> str:
    """A safe snake_case rule name: lower-case, anything else becomes _, never empty."""
    name = re.sub(r"[^a-z0-9_]+", "_", str(raw).strip().lower()).strip("_")
    if not name or not name[0].isalpha():
        name = f"rule_{name}".rstrip("_")
    return name


def settings_problems(name: str, settings: dict) -> list[str]:
    """What is wrong with an existing rule's settings: missing or unknown keys, and anything
    load_payer would reject (unknown rounding, bad dated setting). Empty list = fine."""
    expected = set(_settings_keys(inspect.getsource(RULES[name])))
    problems = [f"missing setting {k!r}" for k in sorted(expected - set(settings))]
    problems += [f"unknown setting {k!r}" for k in sorted(set(settings) - expected)]
    try:
        _rule_entries("draft", {"rules": [{name: settings} if settings else name]})
    except (ValueError, TypeError) as e:
        problems.append(str(e).removeprefix("draft: "))
    return problems


def render_yaml(payer_id: str, draft: dict, files: list[Path]) -> tuple[str, list[str], list[str]]:
    """Render Claude's draft as payer YAML text. Returns (text, reused rule names, new rule names).

    payer_id is the payer the manuals were grouped under; Claude's own payer_id is
    only compared against it. A rule counts as new when its name is not in the
    registry, whatever Claude said.
    """
    reused, new = [], []
    lines = [f"payer_id: {payer_id}",
             f"aliases: {_flow(list(draft.get('aliases') or []))}",
             f"# Drafted by Claude ({MODEL}) from: {', '.join(p.name for p in files)}",
             "# Review before copying into payers/."]
    if str(draft.get("payer_id", "")).strip().upper() != payer_id:
        lines.append(f"# WARNING: Claude gave payer_id {_comment(draft.get('payer_id', ''))!r}; "
                     f"using {payer_id} from the manual file names.")
    lines.append("rules:")
    for r in draft["rules"]:
        raw_name = str(r.get("name", ""))
        name = raw_name.strip()
        if not _RULE_NAME.match(name):
            name = _rule_name(name)
            lines.append(f"  # WARNING: rule name {_comment(raw_name)!r} was not snake_case; renamed {name}")
        try:
            settings = json.loads(r.get("settings_json") or "{}") or {}
        except json.JSONDecodeError:
            settings = None
        if not isinstance(settings, dict):
            lines.append(f"  # WARNING: settings were not a JSON object: {_comment(r.get('settings_json'))}")
            settings = {}
        settings = _dates(settings)
        if name in RULES:
            reused.append(name)
            for problem in settings_problems(name, settings):
                lines.append(f"  # WARNING: {name}: {_comment(problem)}")
            lines.append(f"  # {r.get('code', '')}: source: \"{_comment(r.get('source', ''))}\"")
        else:
            new.append(name)
            lines.append(f"  # NEW RULE (needs code): {r.get('code', '')} - "
                         f"{_comment(r.get('description', '')).rstrip('.')}. "
                         f"Source: \"{_comment(r.get('source', ''))}\"")
        lines.append(f"  - {name}: {_flow(settings)}" if settings else f"  - {name}")
    lines.append("agency_overrides: {}")
    return "\n".join(lines) + "\n", reused, new


def is_up_to_date(out: Path, files: list[Path]) -> bool:
    """True if the draft exists and is newer than every source file."""
    return out.exists() and out.stat().st_mtime >= max(p.stat().st_mtime for p in files)


def draft_all(payer: str | None = None, force: bool = False, client=None,
              manuals_dir: Path = MANUALS_DIR, drafts_dir: Path = DRAFTS_DIR) -> list[str]:
    """Draft a YAML for every payer in manuals_dir (or just `payer`). Returns one summary line each."""
    groups = group_manuals(manuals_dir)
    if payer:
        payer = payer.upper()
        if payer not in groups:
            raise ValueError(f"No manuals for {payer} in {manuals_dir}; found: {', '.join(groups) or 'none'}")
        groups = {payer: groups[payer]}
    summary = []
    for payer_id, files in groups.items():
        out = Path(drafts_dir) / f"{payer_id}.yaml"
        if not force and is_up_to_date(out, files):
            summary.append(f"{payer_id}: up to date, skipped ({out})")
            continue
        try:
            draft = call_claude(payer_id, files, client)
            text, reused, new = render_yaml(payer_id, draft, files)
        except (anthropic.APIError, json.JSONDecodeError, KeyError, RuntimeError) as e:
            summary.append(f"{payer_id}: FAILED - {type(e).__name__}: {e}")
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text)
        summary.append(f"{payer_id}: wrote {out} - {len(reused)} existing rules, "
                       f"{len(new)} new{': ' + ', '.join(new) if new else ''}"
                       f"{f', {n} warning(s) - see # WARNING lines' if (n := text.count('# WARNING')) else ''}")
    return summary
