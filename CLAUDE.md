# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this project is

A claims-adjudication predictor for a synthetic home-care billing dataset (Exchange4Health). For each claim in `claims_to_check.csv`, predict whether the payer will pay or deny it and, if denied, the single denial code it will report. The expected deliverable is `predictions.csv` with columns `claim_id,status,denial_code`.

The project is at a very early stage: `text.py` is a stub, and there are no tests or package layout yet.

## Environment

```bash
source .venv/bin/activate          # Python 3.12; pandas, pydantic, pyyaml, pytest, anthropic installed
pytest                              # run all tests
pytest path/to/test_file.py::test_name   # run a single test
```

`.env` (gitignored) holds secrets such as the Anthropic API key.

## Data locations

- Input data lives **outside this repo**, in `../Resonance - graduate preparation data/`:
  - `claims_history.csv`: about 3,800 adjudicated claims with `status`, `paid_amount`, `denial_code` and `remark`. Use it to check rules and to infer which code wins when several rules break.
  - `claims_to_check.csv`: about 550 claims to predict. Same columns, without the outcome columns.
  - `authorizations.csv`: `auth_id, patient_id, payer_id, service_code, start_date, end_date, units_authorized`.
  - `evv_visits.csv`: one row per visit, with `clock_in`/`clock_out` datetimes and `verification_status` (`verified` / `manual_edit_pending` / `rejected`).
  - `README.md`, `billing_basics.md`, `denial_codes.md`: the task brief and domain rules.
- `payers/` (in this repo, gitignored) holds each payer's provider manual extract and dated bulletins. **Bulletins override the manual from their effective date**, so rules depend on the date of service.

## Domain model

These rules are spread across several docs. Check each one against `claims_history.csv` before relying on it.

- **1 unit = 15 minutes.** `billed_amount` = units × the rate per service code. Service codes: T1019 (personal care), T1005 (respite), S5125 (attendant care).
- **EVV:** only `verified` visits count. A visit belongs to its **clock-in date**, even if it runs past midnight. Same-day visits for the same patient and service are **summed** before converting to units. The minutes-to-units rounding rule differs by payer.
- **Authorizations:** the auth must match the patient, service and payer, and cover the date of service. Paid claims draw units down **in submitted_date order**, so remaining balance is stateful. Simulate claims sequentially (history first, then the claims to check) rather than evaluating each claim on its own.
- **Duplicates:** a frequency-code `1` claim with the same patient, service, date of service and payer as any earlier claim is a duplicate, even if the earlier claim was denied. Corrected claims (frequency `7`, with `original_claim_id`) are never duplicates.
- **One code per claim:** when several rules break, the payer reports only one. The precedence order is not documented, so derive it empirically from the history.
- There is no "today". Judge timeliness by `submitted_date − date_of_service`.

### Payer differences (from `payers/`)

| | PY01 Northwind | PY02 Harbor | PY03 Summit |
|---|---|---|---|
| Rounding | 8-minute rule (remainder ≥ 8 min → +1 unit) | Full 15-min units only | Full 15-min units only |
| Timely filing | 30 days; 45 days for DOS ≥ 2026-08-01 | None | 60 days |
| Modifier | n/a | T1019 needs U2; from DOS 2026-09-01, Sat/Sun T1019 needs U3 | n/a |
| Daily max | n/a | 32 units/day per member across all services (paid total) | n/a |
| Other | | | "Contract-specific" rules may exist (likely D10). Infer from history by agency |

The denial codes D01–D10 and D99 are defined in `denial_codes.md`.

## Data-quality gotchas

The exports are deliberately inconsistent. Normalise the data before applying any rules:
- Date columns mix `YYYY-MM-DD` and `MM/DD/YYYY`, even within one column.
- Expect inconsistent naming and formatting in other fields too (payer IDs, modifiers, blanks). Check the value counts first.
