"""Replay claims in submitted order through each payer's rules."""
import pandas as pd

from claims.rules import replaced_paid_units


def record(claim, paid: bool, state: dict) -> None:
    """Update state after a claim is processed (real outcome for history, prediction otherwise).

    Every claim is marked as seen. A paid claim takes its units off its auth; a paid
    replacement (frequency 7) first gives back the units its paid original used.
    """
    state["seen"].add((claim["patient_id"], claim["service_code"],
                       claim["date_of_service"], claim["payer"]))
    if not paid:
        return
    credit = replaced_paid_units(claim, state)
    if credit:
        auth_id, units = credit
        state["auth_remaining"][auth_id] += units
        del state["paid_units"][claim["original_claim_id"]]
    auth_id = claim["auth_id"]
    if not pd.isna(auth_id) and auth_id in state["auth_remaining"]:
        state["auth_remaining"][auth_id] -= claim["units"]
        state["paid_units"][claim["claim_id"]] = (auth_id, claim["units"])
