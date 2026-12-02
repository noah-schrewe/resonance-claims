"""Shared rule library. One function per rule.

Each rule has the signature rule(claim, settings, state) -> str | None and returns
a denial code or None. `claim` is a cleaned claim row (pandas Series or dict).
`state` is built by load.build_state and kept up to date by the checker:

    seen            set of (patient_id, service_code, date_of_service, payer)
    auths           auth_id -> {patient_id, payer_id, service_code, start_date, end_date}
    auth_remaining  auth_id -> units left
    paid_units      claim_id -> (auth_id, units) for paid claims
    evv_minutes     (patient_id, service_code, day) -> verified minutes
    daily_units     (payer, patient_id, day) -> units paid that day, all services
    paid_days       claim_id -> ((payer, patient_id, day), units) for paid claims

A rule returns None for input that belongs to another rule (e.g. auth_valid
ignores a missing auth number, which is auth_required's job), so every rule is
correct on its own and only the YAML order decides which code wins.
"""
import pandas as pd

from claims.registry import ROUNDING, in_force, rule


def _missing(v) -> bool:
    return v is None or pd.isna(v)


def _evv_key(claim):
    return (claim["patient_id"], claim["service_code"], claim["date_of_service"])

@rule("evv_required")
def evv_required(claim, settings, state):
    """D01: no verified EVV time for the patient, service and date of service."""
    return None if state["evv_minutes"].get(_evv_key(claim), 0) > 0 else "D01"

@rule("evv_units")
def evv_units(claim, settings, state):
    """D09: units billed above the verified EVV minutes, converted with the payer's rounding."""
    minutes = state["evv_minutes"].get(_evv_key(claim), 0)
    if minutes <= 0:
        return None
    rounding = ROUNDING[in_force(settings["rounding"], claim["date_of_service"])]
    return "D09" if claim["units"] > rounding(minutes) else None

@rule("auth_required")
def auth_required(claim, settings, state):
    """D07: no prior authorization number."""
    return "D07" if _missing(claim["auth_id"]) else None

@rule("auth_valid")
def auth_valid(claim, settings, state):
    """D08: auth unknown, for a different patient/service/payer, or not covering the date of service."""
    auth_id = claim["auth_id"]
    if _missing(auth_id):
        return None
    auth = state["auths"].get(auth_id)
    if auth is None:
        return "D08"
    if (auth["patient_id"] != claim["patient_id"]
            or auth["service_code"] != claim["service_code"]
            or auth["payer_id"] != claim["payer"]
            or not auth["start_date"] <= claim["date_of_service"] <= auth["end_date"]):
        return "D08"
    return None

@rule("auth_balance")
def auth_balance(claim, settings, state):
    """D02: units billed above what is left on the authorization."""
    auth_id = claim["auth_id"]
    if _missing(auth_id) or auth_id not in state["auth_remaining"]:
        return None
    available = state["auth_remaining"][auth_id]
    credit = replaced_paid_units(claim, state)
    if credit and credit[0] == auth_id:
        available += credit[1]
    return "D02" if claim["units"] > available else None

@rule("timely_filing")
def timely_filing(claim, settings, state):
    """D03: submitted more than `days` days after the date of service."""
    dos = claim["date_of_service"]
    limit = in_force(settings["days"], dos)
    if (claim["submitted_date"] - dos).days > limit:
        return "D03"
    return None

@rule("duplicate")
def duplicate(claim, settings, state):
    """D05: a new claim (frequency 1) repeating an earlier claim's patient, service, date and payer."""
    key = (claim["patient_id"], claim["service_code"], claim["date_of_service"], claim["payer"])
    if claim["frequency_code"] == 1 and key in state["seen"]:
        return "D05"
    return None

@rule("modifier")
def modifier(claim, settings, state):
    """D04: a `service_code` claim without the required modifier (`weekend` on Sat/Sun, else `weekday`)."""
    if claim["service_code"] != settings["service_code"]:
        return None
    dos = claim["date_of_service"]
    required = in_force(settings["weekend" if dos.weekday() >= 5 else "weekday"], dos)
    return None if claim.get("modifier") == required else "D04"

@rule("daily_max")
def daily_max(claim, settings, state):
    """D06: patient's units already paid that day (all services, this payer) plus this claim's above `units`."""
    key = _day_key(claim)
    paid = state["daily_units"].get(key, 0)
    credit = replaced_paid_day(claim, state)
    if credit and credit[0] == key:
        paid -= credit[1]
    limit = in_force(settings["units"], claim["date_of_service"])
    return "D06" if paid + claim["units"] > limit else None

@rule("unit_multiple")
def unit_multiple(claim, settings, state):
    """D10: units not a whole multiple of `multiple` (e.g. 4 = whole hours of 15-minute units)."""
    multiple = in_force(settings["multiple"], claim["date_of_service"])
    return "D10" if claim["units"] % multiple else None


def _day_key(claim):
    return (claim["payer"], claim["patient_id"], claim["date_of_service"])


def replaced_paid_day(claim, state):
    """((payer, patient_id, day), units) of the paid original a frequency-7 replacement supersedes, else None."""
    original = claim.get("original_claim_id")
    if claim["frequency_code"] != 7 or _missing(original):
        return None
    return state["paid_days"].get(original)


def replaced_paid_units(claim, state):
    """(auth_id, units) of the paid original a frequency-7 replacement supersedes, else None."""
    original = claim.get("original_claim_id")
    if claim["frequency_code"] != 7 or _missing(original):
        return None
    return state["paid_units"].get(original)
