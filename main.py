"""python main.py validate | check [--payer PY01]

validate  print match rates per payer, per-code precision/recall and the
          predicted-vs-actual table; write out/mismatches.csv
check     write out/predictions.csv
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
    parser.add_argument("command", choices=["validate", "check"])
    parser.add_argument("--payer", help="only apply this payer's rules, e.g. PY01")
    args = parser.parse_args()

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
