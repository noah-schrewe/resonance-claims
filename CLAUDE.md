# Claims checker

A Python tool that predicts whether a home care claim will be paid or denied, and the one denial code the payer will report. It runs on the synthetic data pack in `data/` (see `data/README.md`). The output is `out/predictions.csv` with columns `claim_id,status,denial_code`.

Build Northwind (PY01) first. Harbor (PY02) and Summit (PY03) come later and should need mostly new YAML, not new code.

## Structure

```
claims-checker/
  main.py              # python main.py validate | check [--payer PY01]
  data/                # the data pack, read-only
  payers/
    PY01.yaml          # payer aliases + ordered rule list with settings
  claims/
    load.py            # read and clean the CSVs, build state lookups
    registry.py        # RULES dict, @rule decorator, ROUNDING table, in_force(), load_payer()
    rules.py           # shared rule library, one function per rule
    checker.py         # replay claims in submitted order, run each payer's rules
    report.py          # match rate vs history, predictions.csv
  tests/
    test_rules.py      # edge cases per rule
    payers/PY01.csv    # a few claims with expected codes
  out/                 # generated output
```

## How it works

- **Rules** live in `rules.py`. Each has the signature `rule(claim, settings, state) -> str | None` and returns a denial code (e.g. `"D03"`) or `None`. Each registers itself with `@rule("name")`. Rules are general and driven by settings; no payer-specific logic in code.
- **Payer YAML** lists which rules a payer uses, with settings, in order. The list order is the payer's precedence: the checker stops at the first rule that returns a code. A rule with no settings is a bare name; one with settings is a dict. Optional `agency_overrides` add rules for specific agencies.
- **Dated settings** are lists of `[start_date, value]`. Rules read every setting through `in_force(value, day)`, which returns the value in force on that day (plain values pass through).
- **`load_payer`** returns aliases and an ordered list of `(rule_name, settings)`, and raises an error at load time for any unknown rule or rounding name.
- **`checker.py`** merges `claims_history.csv` and `claims_to_check.csv`, sorts by `submitted_date` then `claim_id`, and runs each claim through its payer's rules. History claims use their real outcome; to-check claims use the prediction. After each claim, mark it as seen and, if paid, deduct its units from the authorization (and later add to the patient's daily paid units).
- Claims for payers with no YAML yet are skipped.

## Data cleaning (load.py)

- Payer names come in several spellings; map them to PY01/PY02/PY03 using each payer's `aliases`.
- Dates come as `YYYY-MM-DD` or `MM/DD/YYYY`; parse both to pandas `Timestamp` (`datetime64`); YAML dates are converted to `pd.Timestamp` by `load_payer`.
- Strip whitespace from service codes; strip and uppercase modifiers.
- Drop exact duplicate rows in `claims_history.csv` (export duplicates, not D05 duplicates).
- EVV: only `verified` visits count. A visit belongs to its clock-in date. Sum minutes per patient, service and day.

## Northwind rules (Phase 1), in order

| Rule | Code | Check |
|---|---|---|
| `duplicate` | D05 | Frequency 1 claim with same patient, service, date of service and payer as an earlier claim |
| `auth_required` | D07 | No auth number |
| `auth_valid` | D08 | Auth unknown, wrong patient/service/payer, or date of service outside its dates |
| `timely_filing` | D03 | Submitted more than N days after date of service (30, or 45 from 1 Aug 2026) |
| `evv_required` | D01 | No verified EVV visit that day |
| `evv_units` | D09 | Units above verified minutes converted with the payer's rounding (`eight_minute` for PY01) |
| `auth_balance` | D02 | Units above what is left on the auth |

This order is a first guess; tune it from the validate mismatches.

## Commands

- `python main.py validate` — run on history, print match rate (status and code) overall and per payer, a predicted-vs-actual code table, and write `out/mismatches.csv`.
- `python main.py check` — write `out/predictions.csv`.
- `pytest` — run tests.

## Conventions

- Keep it simple: pandas, PyYAML, pytest. No classes unless needed.
- Rules must not depend on each other; shared data goes in `state`.
- No AI calls in the checker. AI (explanations, drafting payer YAML) is a later, separate step.
- Keep the API key in an environment variable, never in code.
