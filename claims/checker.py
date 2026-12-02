"""Replay claims in submitted order through each payer's rules.

run           merges history and to-check claims, sorts them, and replays them in order
check_claim   predicts one claim's outcome (reads state, never changes it)
update_state  applies one claim's outcome to state (the only place state changes)

History claims update state with their real outcome; to-check claims with the prediction.
"""
import pandas as pd

from claims.registry import RULES
from claims.rules import _day_key, _missing, replaced_paid_day, replaced_paid_units  # also registers every rule

RESULT_COLUMNS = ["claim_id", "payer", "source", "pred_status", "pred_code",
                  "actual_status", "actual_code"]


def run(history: pd.DataFrame, to_check: pd.DataFrame, payers: dict, state: dict) -> pd.DataFrame:
    """Replay every claim in (submitted_date, claim_id) order; return one result row per claim.

    `payers` maps payer_id to its ordered rule entries (registry.load_payers).
    A claim whose payer has no rules yet gets pred_status "no_rules" (skip it when
    reporting) but still updates state, so later claims see it.
    Raises ValueError if a claim_id is in both history and to_check.
    """
    both = set(history["claim_id"]) & set(to_check["claim_id"])
    if both:
        raise ValueError(f"claim_id in both history and to-check: {sorted(both)[:10]}")
    claims = pd.concat([history.assign(source="history"),
                        to_check.assign(source="check")], ignore_index=True)
    claims = claims.sort_values(["submitted_date", "claim_id"], kind="stable")

    results = []
    for claim in claims.to_dict("records"):
        rules = payers.get(claim["payer"])
        if not rules:  # no YAML, or YAML with no rules yet (payer not built)
            status, code = "no_rules", None
        else:
            status, code = check_claim(claim, rules, state)

        real = claim["status"] if claim["source"] == "history" else status
        update_state(claim, real, state)
        results.append({"claim_id": claim["claim_id"], "payer": claim["payer"],
                        "source": claim["source"],
                        "pred_status": status, "pred_code": code,
                        "actual_status": _none(claim.get("status")),
                        "actual_code": _none(claim.get("denial_code"))})
    # dtype=object keeps missing codes/statuses as None (a str column would turn them into NaN),
    # and the fixed columns keep an empty replay from returning a frame with no columns.
    return pd.DataFrame(results, columns=RESULT_COLUMNS, dtype=object)


def check_claim(claim, rules, state) -> tuple[str, str | None]:
    """Run a payer's rules in order; the first denial code wins. Returns (status, code)."""
    for name, settings in rules:
        code = RULES[name](claim, settings, state)
        if code:
            return "denied", code
    return "paid", None


def update_state(claim, status: str, state: dict) -> None:
    """Update state after a claim is processed.

    Every claim is marked as seen. A paid claim takes its units off its auth; a paid
    replacement (frequency 7) first gives back the units its paid original used.
    A paid claim also adds its units to the patient's daily paid total (daily_units),
    and a paid replacement first takes its paid original's units off that total.
    """
    state["seen"].add((claim["patient_id"], claim["service_code"],
                       claim["date_of_service"], claim["payer"]))
    if status != "paid":
        return
    day_credit = replaced_paid_day(claim, state)
    if day_credit:
        key, units = day_credit
        state["daily_units"][key] -= units
        del state["paid_days"][claim["original_claim_id"]]
    key = _day_key(claim)
    state["daily_units"][key] = state["daily_units"].get(key, 0) + claim["units"]
    state["paid_days"][claim["claim_id"]] = (key, claim["units"])
    credit = replaced_paid_units(claim, state)
    if credit:
        auth_id, units = credit
        state["auth_remaining"][auth_id] += units
        del state["paid_units"][claim["original_claim_id"]]
    auth_id = claim["auth_id"]
    if not _missing(auth_id) and auth_id in state["auth_remaining"]:
        state["auth_remaining"][auth_id] -= claim["units"]
        state["paid_units"][claim["claim_id"]] = (auth_id, claim["units"])


def _none(v):
    """NaN/None -> None, so missing actuals read the same for every row."""
    return None if _missing(v) else v
