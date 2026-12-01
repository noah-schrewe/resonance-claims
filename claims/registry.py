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

    Dated settings come from load_payer as [[pd.Timestamp, value], ...] sorted by
    start date; plain values pass through unchanged.
    """
    if not isinstance(value, list):
        return value
    current = None
    for start, v in value:
        if day >= start:
            current = v
    return current


def _is_dated(v):
    return (isinstance(v, list) and v and all(
        isinstance(x, (list, tuple)) and len(x) == 2 and isinstance(x[0], (dt.date, pd.Timestamp))
        for x in v))


def _dated(v):
    """Convert a dated setting's start dates to pd.Timestamp and sort them."""
    if not _is_dated(v):
        return v
    return sorted(([pd.Timestamp(start), val] for start, val in v), key=lambda x: x[0])


def load_payer(path) -> list[tuple[str, dict]]:
    """Read a payer YAML and return its ordered rule entries [(rule_name, settings)].

    A missing or empty `rules` key gives [] (payer not built yet). Raises
    ValueError for an unknown rule or rounding name.
    """
    cfg = yaml.safe_load(Path(path).read_text()) or {}
    entries = []
    for item in cfg.get("rules") or []:
        if isinstance(item, str):
            name, settings = item, {}
        else:
            (name, settings), = item.items()
            settings = dict(settings or {})
        if name not in RULES:
            raise ValueError(f"{path}: unknown rule {name!r}")
        if "rounding" in settings and settings["rounding"] not in ROUNDING:
            raise ValueError(f"{path}: unknown rounding {settings['rounding']!r}")
        entries.append((name, {k: _dated(v) for k, v in settings.items()}))
    return entries


def load_aliases(payers_dir) -> dict[str, str]:
    """Map every payer spelling (stripped, upper-cased) to its payer_id, from payers/*.yaml."""
    aliases = {}
    for path in sorted(Path(payers_dir).glob("*.yaml")):
        cfg = yaml.safe_load(path.read_text()) or {}
        payer_id = cfg["payer_id"]
        for name in [payer_id, *(cfg.get("aliases") or [])]:
            key = str(name).strip().upper()
            if aliases.get(key, payer_id) != payer_id:
                raise ValueError(f"Alias {name!r} maps to both {aliases[key]} and {payer_id}")
            aliases[key] = payer_id
    return aliases
