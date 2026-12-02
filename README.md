# Claims checker

Predicts whether a home care claim will be **paid or denied** and, if denied, the **one denial code** the payer will report. It is built for the synthetic Exchange4Health data pack: 12 agencies billing three payers (Northwind PY01, Harbor PY02, Summit PY03) between June and November 2026.

Each payer's rules live in a YAML file in `payers/`. The rules themselves are shared Python functions, so adding a payer means mostly writing YAML, not code. A separate, optional command uses Claude to draft that YAML from the payer's provider manual. A person reviews each draft before it is used.

## Results

`python main.py validate` replays the 3,830 adjudicated history claims and compares predictions with what the payers actually did:

| Payer | Claims | Status match | Status + code match |
|---|---|---|---|
| PY01 Northwind | 1,410 | 98.4% | 94.8% |
| PY02 Harbor | 1,385 | 98.2% | 97.5% |
| PY03 Summit | 1,035 | 98.6% | 96.4% |
| **All** | **3,830** | **98.4%** | **96.2%** |

Of the 144 mismatches, 73 are `D99` denials (manual review / "contact payer"). No rule in the documents explains these, so the checker never predicts them. Most of the others are claims that break more than one rule, where the payer reported a different code from the one the rule order picks.

## Quick start

Requires Python 3.12 (the version it was tested with).

```bash
python -m venv .venv
.venv/bin/pip install pandas pyyaml pytest anthropic   # anthropic is only needed for `draft`

# The data pack is not committed (data/ is git-ignored). Copy its four CSVs in:
#   data/claims_history.csv  data/claims_to_check.csv
#   data/authorizations.csv  data/evv_visits.csv

.venv/bin/python main.py validate      # score against history, write out/mismatches.csv
.venv/bin/python main.py check         # write out/predictions.csv
.venv/bin/pytest                       # run the tests
```

## Commands

| Command | What it does |
|---|---|
| `main.py validate [--payer PY01]` | Replays history and prints the match rate per payer, precision and recall per denial code, and a predicted-vs-actual table. Writes every mismatch, with the claim's details, to `out/mismatches.csv`. |
| `main.py check [--payer PY01]` | Predicts every claim in `claims_to_check.csv` and writes `out/predictions.csv`. It uses the same columns as history, with `status`, `paid_amount`, `denial_code` and `remark` filled in. The remark is history's most common remark for that payer and code. |
| `main.py draft [PY02] [--force]` | Asks Claude to draft payer YAML from `manuals/` into `out/drafts/`. See [Drafting payer rules with Claude](#drafting-payer-rules-with-claude). |

`--payer` applies only that payer's rules. Other payers' claims are still replayed, so authorization balances and duplicate checks stay correct, but they are left out of the output.

## How it works

### Replay in submission order

An outcome often depends on earlier claims: a duplicate needs an earlier claim to repeat, and an authorization balance goes down with every paid claim. So `checker.run` merges history and to-check claims, sorts them by `submitted_date` then `claim_id`, and replays them one at a time:

1. `check_claim` runs the payer's rules in order. The **first rule that returns a code wins**, because a payer reports only one code.
2. `update_state` records the outcome. History claims use their real status and to-check claims use the prediction. A paid claim takes its units off its authorization and adds them to the patient's daily total. A paid replacement (frequency code 7) first gives back the units its original used.

Every lookup is a dict, so the whole data pack replays in about a tenth of a second.

### Rules

Each rule in `claims/rules.py` has the signature `rule(claim, settings, state) -> code | None` and registers itself with `@rule("name")`. Rules contain no payer-specific logic. A rule ignores input that belongs to another rule (for example, `auth_valid` skips a missing auth number), so the YAML order alone decides which code wins.

| Rule | Code | Denies when |
|---|---|---|
| `duplicate` | D05 | A new claim repeats an earlier claim's patient, service, date of service and payer |
| `auth_required` | D07 | There is no authorization number |
| `auth_valid` | D08 | The authorization is unknown, belongs to another patient, service or payer, or doesn't cover the date of service |
| `timely_filing` | D03 | The claim is submitted more than `days` after the date of service |
| `evv_required` | D01 | There is no verified EVV visit for that patient, service and day |
| `evv_units` | D09 | Units exceed the verified minutes, converted with the payer's `rounding` (`floor` or `eight_minute`) |
| `auth_balance` | D02 | Units exceed what is left on the authorization |
| `modifier` | D04 | A `service_code` claim lacks the required `weekday` or `weekend` modifier |
| `daily_max` | D06 | Units already paid that day for the patient (all services) plus this claim exceed `units` |
| `unit_multiple` | D10 | Units are not a multiple of `multiple` (4 = whole hours) |

### Payer YAML

```yaml
payer_id: PY01
aliases: [Northwind Health Plan, NORTHWIND HP]     # spellings found in the data
rules:                                             # order = the payer's precedence
  - duplicate
  - auth_required
  - auth_valid
  - timely_filing: {days: [[null, 30], [2026-08-01, 45]]}
  - evv_required
  - evv_units: {rounding: eight_minute}
  - auth_balance
```

A rule with no settings is a bare name. A **dated setting** is a list of `[start_date, value]` pairs, and the value in force on the claim's date of service applies, so a bulletin that changes a limit from a given date is one line. `load_payer` rejects unknown rule or rounding names when the file is loaded. A payer with no YAML, or an empty `rules` list, gets `no_rules` and is left out of the reports.

What differs between the three payers:

- **PY01 Northwind:** filing limit of 30 days, rising to 45 from 1 Aug 2026 (July bulletin). Uses eight-minute rounding.
- **PY02 Harbor:** no filing limit. T1019 needs modifier U2, and from 1 Sep 2026 U3 at weekends (August bulletin). Maximum of 32 units per patient per day. Uses floor rounding.
- **PY03 Summit:** filing limit of 60 days. From 1 Jul 2026, units must be whole hours. The manual points to a contract amendment that is not in the pack, so this rule was inferred from history. Uses floor rounding.

### Data cleaning

`claims/load.py` reads every column as text and cleans it explicitly. An unexpected value raises an error rather than being guessed at. It:

- maps payer spellings to IDs using each YAML's `aliases`
- parses both `YYYY-MM-DD` and `MM/DD/YYYY` dates
- trims service codes and upper-cases modifiers
- drops exact duplicate export rows (not the same thing as D05 duplicates)
- counts only `verified` EVV visits, assigns each visit to its clock-in date, and sums minutes per patient, service and day

## Drafting payer rules with Claude

`main.py draft` turns provider manuals into a first-draft payer YAML. It is separate from the checker, which never calls an AI model.

- Put markdown files in `manuals/`, named `<payer_id>_<anything>.md`. Manuals and bulletins for the same payer go into one call, so a bulletin is read with the manual it amends.
- Claude receives a catalogue of the existing rules, built from the code (each rule's docstring and the setting keys it reads). It is told to reuse those rules. A requirement no existing rule can express comes back marked `# NEW RULE (needs code)`.
- Every rule in the draft quotes the sentence in the manual that it comes from. Settings that would fail `load_payer` are flagged with `# WARNING` comments.
- Drafts are written to `out/drafts/`, never to `payers/`. **Copying a draft into `payers/` is the human approval step.**
- A draft that is newer than its manuals is skipped. Use `--force` after changing `rules.py` or the prompt.

It needs an API key in `ANTHROPIC_API_KEY`, or in `.env` as `ANTHROPIC_API_KEY=` or `CLAUDE_API=`. `.env` is git-ignored.

## Project layout

```
main.py              CLI: validate | check | draft
claims/
  load.py            read and clean the CSVs, build the state lookups
  registry.py        rule registry, rounding table, dated settings, payer YAML loading
  rules.py           the shared rule library
  checker.py         run / check_claim / update_state
  report.py          scoring and predictions.csv
  author.py          Claude-drafted payer YAML (draft command only)
payers/              one YAML per payer: aliases and ordered rules
manuals/             payer provider manuals and bulletins (input to draft)
data/                the data pack (not committed)
out/                 generated: predictions.csv, mismatches.csv, drafts/
tests/               pytest suite (129 tests)
```

## Limitations

- **D99 is not predicted.** These denials have no rule behind them in the documents.
- **The order of the rules is tuned from history.** Where a claim breaks several rules, the YAML order is a best fit to past outcomes, not something the payers publish.
- **Summit's whole-hour rule is inferred** from history, not from a document in the pack.
- **Paid amount is assumed to be the billed amount.** No partial payments are modelled.
