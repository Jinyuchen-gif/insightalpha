"""CLI entry point for the InsightAlpha DeepDive pipeline.

Usage:
    python main.py run --ticker 600519 --data data/sample_600519.json [--resume]
"""

import argparse
import sys

from harness.orchestrator import HaltError, run_pipeline


def main(argv=None):
    parser = argparse.ArgumentParser(prog="insightalpha")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run the DeepDive workflow")
    run.add_argument("--ticker", required=True)
    run.add_argument("--data", required=True, help="path to the data pack JSON")
    run.add_argument("--resume", action="store_true",
                     help="resume from the last checkpoint in state/")
    args = parser.parse_args(argv)

    if args.command == "run":
        try:
            out = run_pipeline(args.ticker, args.data, resume=args.resume)
        except HaltError as e:
            print(f"Run halted (recoverable): {e}", file=sys.stderr)
            print("Fix the cause and re-run with --resume.", file=sys.stderr)
            return 2
        print(f"Report published: {out}")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
