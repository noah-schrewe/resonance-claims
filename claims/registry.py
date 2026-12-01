import datetime as dt
from pathlib import Path

import pandas as pd
import yaml

RULES, ROUNDING = {}, {}

def rule(name):
    def wrap(fn):
        RULES[name] = fn
        return fn
    return wrap

ROUNDING["floor"] = lambda m: m // 15
ROUNDING["eight_minute"] = lambda m: m // 15 + (m % 15 >= 8)

def in_force(value, day):
    """Return the setting value in force on `day` (the claim's date_of_service).

    Dated settings come from load_payer as [[start, value], ...] sorted by start,
    where start is a pd.Timestamp or None (no start date, only allowed first).
    A day before every start date gets the earliest value. Plain values pass
    through unchanged.
    """
    if not isinstance(value, list):
        return value
    current = value[0][1]
    for start, v in value:
        if start is None or day >= start:
            current = v
    return current


def _is_dated(v):
    """A dated setting: a list of [start, value] pairs, start a date or null (no start date)."""
    return (isinstance(v, list) and v and all(
        isinstance(x, (list, tuple)) and len(x) == 2
        and (x[0] is None or isinstance(x[0], (dt.date, pd.Timestamp)))
        for x in v))


def _dated(v):
    """Convert a dated setting's start dates to pd.Timestamp and sort them (no start date first)."""
    if not _is_dated(v):
        return v
    if sum(start is None for start, _ in v) > 1:
        raise ValueError(f"Dated setting has more than one entry without a start date: {v}")
    entries = [[None if start is None else pd.Timestamp(start), val] for start, val in v]
    return sorted(entries, key=lambda x: (x[0] is not None, x[0] or pd.Timestamp.min))


def _values(v):
    """Every value a setting can take: each value of a dated setting, else the plain value."""
    return [val for _, val in v] if _is_dated(v) else [v]


def load_payer(path) -> list[tuple[str, dict]]:
    """Read a payer YAML and return its ordered rule entries [(rule_name, settings)].

    A missing or empty `rules` key gives [] (payer not built yet). Raises
    ValueError for an unknown rule or rounding name.
    """
    return _rule_entries(path, yaml.safe_load(Path(path).read_text()) or {})


def _rule_entries(path, cfg) -> list[tuple[str, dict]]:
    """Ordered rule entries from a parsed payer YAML; `path` is only used in error messages."""
    entries = []
    for item in cfg.get("rules") or []:
        if isinstance(item, str):
            name, settings = item, {}
        else:
            (name, settings), = item.items()
            settings = dict(settings or {})
        if name not in RULES:
            raise ValueError(f"{path}: unknown rule {name!r}")
        for rounding in _values(settings["rounding"]) if "rounding" in settings else []:
            if not isinstance(rounding, str) or rounding not in ROUNDING:
                raise ValueError(f"{path}: unknown rounding {rounding!r}")
        entries.append((name, {k: _dated(v) for k, v in settings.items()}))
    return entries


def _payer_configs(payers_dir) -> dict[str, tuple[Path, dict]]:
    """Map each payer_id to (path, parsed YAML) from payers/*.yaml, read once each.

    Files are read in sorted name order; if two files share a payer_id, only the
    first is used and the later ones are ignored.
    """
    configs = {}
    for path in sorted(Path(payers_dir).glob("*.yaml")):
        cfg = yaml.safe_load(path.read_text()) or {}
        configs.setdefault(cfg["payer_id"], (path, cfg))
    return configs


def load_aliases(payers_dir) -> dict[str, str]:
    """Map every payer spelling (stripped, upper-cased) to its payer_id, from payers/*.yaml."""
    aliases = {}
    for payer_id, (_, cfg) in _payer_configs(payers_dir).items():
        for name in [payer_id, *(cfg.get("aliases") or [])]:
            key = str(name).strip().upper()
            if aliases.get(key, payer_id) != payer_id:
                raise ValueError(f"Alias {name!r} maps to both {aliases[key]} and {payer_id}")
            aliases[key] = payer_id
    return aliases


def load_payers(payers_dir) -> dict[str, list[tuple[str, dict]]]:
    """Map each payer_id to its ordered rule entries, from payers/*.yaml (first file per payer_id)."""
    return {payer_id: _rule_entries(path, cfg)
            for payer_id, (path, cfg) in _payer_configs(payers_dir).items()}
