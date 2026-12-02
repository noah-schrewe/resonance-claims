"""python main.py validate | check [--payer PY01]
       python main.py draft MANUAL [MANUAL ...] --payer-id PY04 [--out PATH] [--force]

validate  print match rates per payer, per-code precision/recall and the
          predicted-vs-actual table; write out/mismatches.csv
check     write out/predictions.csv
draft     ask Claude to draft a payer YAML from its provider manual(s) and
          bulletins; written to payers/drafts/<payer-id>.yaml for review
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
    parser.add_argument("manuals", nargs="*", type=Path, help="draft: manual/bulletin files (.md, .txt, .pdf)")
    parser.add_argument("--payer", help="only apply this payer's rules, e.g. PY01")
    parser.add_argument("--payer-id", help="draft: payer_id for the new YAML, e.g. PY04")
    parser.add_argument("--out", type=Path, help="draft: output path (default payers/drafts/<payer-id>.yaml)")
    parser.add_argument("--force", action="store_true", help="draft: overwrite an existing output file")
    args = parser.parse_args()

    if args.command == "draft":
        if not args.manuals or not args.payer_id:
            parser.error("draft needs at least one manual and --payer-id")
        from claims.draft import draft_payer  # only the draft command needs the Anthropic SDK
        try:
            draft_payer(args.manuals, args.payer_id,
                        args.out or PAYERS_DIR / "drafts" / f"{args.payer_id}.yaml", args.force)
        except (FileExistsError, FileNotFoundError, RuntimeError) as e:
            parser.exit(1, f"error: {e}\n")
        return
    if args.manuals:
        parser.error(f"{args.command} takes no manual files")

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
