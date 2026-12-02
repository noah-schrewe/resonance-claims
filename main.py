"""python main.py validate | check [--payer PY01] | draft [PY02] [--force]

validate  print match rates per payer, per-code precision/recall and the
          predicted-vs-actual table; write out/mismatches.csv
check     write out/predictions.csv
draft     ask Claude to draft payer YAML from manuals/*.md into out/drafts/
          (one call per payer; skips drafts newer than their manuals unless --force).
          Use --force after changing rules.py or the prompt: the skip check only
          looks at the manuals' timestamps.
"""
import argparse
from pathlib import Path

from claims.checker import run
from claims.load import PAYERS_DIR, build_state, load_all
from claims.registry import load_payers
from claims.report import score, write_predictions

OUT_DIR = Path(__file__).resolve().parent / "out"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["validate", "check", "draft"])
    parser.add_argument("target", nargs="?", help="draft only: one payer, e.g. PY02")
    parser.add_argument("--payer", help="only apply this payer's rules, e.g. PY01")
    parser.add_argument("--force", action="store_true", help="draft only: redo up-to-date drafts (needed after changing rules.py or the prompt)")
    args = parser.parse_args()

    if args.command == "draft":
        from claims.author import draft_all  # only the draft command needs the API client
        try:
            for line in draft_all(args.target or args.payer, force=args.force):
                print(line)
        except (RuntimeError, ValueError) as e:
            parser.exit(1, f"error: {e}\n")
        return
    if args.target:
        parser.error(f"unexpected argument {args.target!r} for {args.command}")

    payers = load_payers(PAYERS_DIR)
    if args.payer:
        if args.payer not in payers:
            parser.error(f"unknown payer {args.payer}; known: {', '.join(sorted(payers))}")
        # Other payers' claims still replay (as no_rules) so state stays right.
        payers = {args.payer: payers[args.payer]}
    data = load_all()
    results = run(data["history"], data["to_check"], payers, build_state(data))

    if args.command == "validate":
        report = score(results, data["history"])
        print(report["summary"].to_string(float_format="{:.1%}".format), end="\n\n")
        print(report["by_code"].to_string(float_format="{:.2f}".format), end="\n\n")
        print(report["confusion"].to_string())
        path = OUT_DIR / "mismatches.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        report["mismatches"].to_csv(path, index=False, date_format="%Y-%m-%d")
        print(f"\n{len(report['mismatches'])} mismatches written to {path}")
    else:
        path = OUT_DIR / "predictions.csv"
        out = write_predictions(results, data["to_check"], data["history"], path)
        print(f"{len(out)} predictions written to {path}")


if __name__ == "__main__":
    main()
