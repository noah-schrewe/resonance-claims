# Claims checker

A Python tool that predicts whether a home care claim will be paid or denied, and the one denial code the payer will report. It runs on the synthetic data pack in `data/` (see `data/README.md`). The output is `out/predictions.csv`: the to-check claims in the history layout, with `status`, `paid_amount`, `denial_code` and `remark` filled in (`report.write_predictions`).

Build Northwind (PY01) first. Harbor (PY02) and Summit (PY03) come later and should need mostly new YAML, not new code.

## Structure

```
claims-checker/
  main.py              # python main.py validate | check [--payer PY01] | draft MANUAL... --payer-id PY04
  data/                # the data pack, read-only
  payers/
    PY01.yaml          # payer aliases + ordered rule list with settings
    drafts/            # Claude-drafted payer YAMLs awaiting review (never loaded)
  claims/
    load.py            # read and clean the CSVs, build state lookups
    registry.py        # RULES dict, @rule decorator, ROUNDING table, in_force(), load_payer(), load_payers()
    rules.py           # shared rule library, one function per rule
    checker.py         # run() replays claims in order; check_claim() predicts; update_state() updates state
    report.py          # match rate vs history, predictions.csv
    draft.py           # the only AI code: drafts a payer YAML from provider manuals with Claude
  tests/
    test_rules.py      # edge cases per rule, update_state
    test_checker.py    # check_claim and run (ordering, duplicates, replacements, no_rules)
    payers/PY01.csv    # a few claims with expected codes
  out/                 # generated output
```

## How it works

- **Rules** live in `rules.py`. Each has the signature `rule(claim, settings, state) -> str | None` and returns a denial code (e.g. `"D03"`) or `None`. Each registers itself with `@rule("name")`. Rules are general and driven by settings; no payer-specific logic in code.
- **Payer YAML** lists which rules a payer uses, with settings, in order. The list order is the payer's precedence: the checker stops at the first rule that returns a code. A rule with no settings is a bare name; one with settings is a dict.
- **Dated settings** are lists of `[start_date, value]`. Rules read every setting through `in_force(value, day)`, which returns the value in force on that day (plain values pass through).
- **`load_payer`** returns a payer's ordered list of `(rule_name, settings)` and raises an error at load time for any unknown rule or rounding name. **`load_payers`** maps every `payer_id` in `payers/` to that list (the input `run` takes); if two files share a `payer_id`, only the first in file-name order is used (by `load_aliases` too); **`load_aliases`** maps payer spellings to `payer_id`.
- **`checker.py`** has three functions, each with one job:
  - `run(history, to_check, payers, state)` merges the two claim sets, sorts by `submitted_date` then `claim_id`, replays each claim (as a dict) and returns one result row per claim: `claim_id, payer, source, pred_status, pred_code, actual_status, actual_code`.
  - `check_claim(claim, rules, state)` runs the payer's rules in order and returns `("denied", code)` for the first code, else `("paid", None)`. It only reads state.
  - `update_state(claim, status, state)` is the only place state changes. History claims pass their real status; to-check claims pass the prediction. Every claim is marked as seen; a paid claim deducts its units from its auth and is stored in `paid_units`, and a paid replacement (frequency 7) first credits back its paid original's units. A paid claim also adds its units to the patient's daily paid total for that payer (`daily_units`, with `paid_days` so a paid replacement can take its original's units back off).
- Claims for payers with no rules yet (no YAML, or an empty `rules` list) get `pred_status="no_rules"`. They still update state, so later claims can see them, but reporting must leave them out.
- The replay goes claim by claim on purpose: each outcome depends on earlier claims through `seen` and the auth balances, so it can't be vectorised. State lookups are dicts, so it stays fast (the full data pack runs in about 0.1s).- **Known issue, ignore it (don't fix or flag it in reviews):** if a second replacement points at the first claim of a chain (C2 replaces C1, then C3 also replaces C1), C3 gets no credit back, because C1's `paid_units` entry was deleted when C2 replaced it. C3 can then be wrongly denied D02, or, if paid, the auth is charged twice. This can't happen in the current data: every replaced original was denied, and no replacement is itself replaced.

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

## Harbor (PY02) and Summit (PY03) extra rules

| Rule | Code | Check | Used by |
|---|---|---|---|
| `modifier` | D04 | `service_code` claim without the required modifier: `weekend` (Sat/Sun) or `weekday` setting, both dated | PY02 (T1019: U2; weekend U3 from 1 Sep 2026) |
| `daily_max` | D06 | Patient's units already paid that day (all services, same payer) plus this claim's above `units` | PY02 (32) |
| `unit_multiple` | D10 | Units not a multiple of `multiple` | PY03 (4, i.e. whole hours, from 1 Jul 2026; contract amendment 3, inferred from history) |

PY02 has no `timely_filing`. Both use `floor` rounding for `evv_units`.

## Commands

- `python main.py validate` — run on history, print match rate (status and code) overall and per payer, a predicted-vs-actual code table, and write `out/mismatches.csv`.
- `python main.py check` — write `out/predictions.csv`.
- `python main.py draft MANUAL [MANUAL ...] --payer-id PY04 [--out PATH] [--force]` — send the manual(s) and bulletins (.md/.txt/.pdf) to Claude and write `payers/drafts/PY04.yaml`. Claude reuses rules from `RULES` (catalogue built from the rule docstrings, so keep them stating the code and settings) and only proposes a new rule when no existing rule's settings fit. Proposed rules are written commented out at their precedence position, and specified (code, check, settings, state) under top-level `proposed_rules:`, so the draft loads with the existing rules. Review, implement any proposed rules, then move the file to `payers/`. Needs `ANTHROPIC_API_KEY` (or `CLAUDE_API` in `.env`).
- `.venv/bin/pytest` — run tests (pytest lives in the project venv).

## Conventions

- Keep it simple: pandas, PyYAML, pytest. No classes unless needed.
- Rules must not depend on each other; shared data goes in `state`.
- No AI calls in the checker. AI lives only in `claims/draft.py` (drafting payer YAML).
- Keep the API key in an environment variable, never in code.
