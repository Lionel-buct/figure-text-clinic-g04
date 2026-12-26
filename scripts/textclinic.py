#!/usr/bin/env python3
"""Command line entry for the Figure Text Clinic skill.

Examples:
    python textclinic.py doctor
    python textclinic.py inspect --input-dir /input --work /app/work
    python textclinic.py apply --plan /app/work/plan.json --original /input/original.png --out /app/output/figure.png
    python textclinic.py audit --plan /app/work/plan.json --original /input/original.png --candidate /app/output/figure.png --case /input/case.json
"""

from __future__ import annotations

import argparse
import sys

from textclinic_lib import __version__
from textclinic_lib.raster import register


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="textclinic",
        description="Scientific figure label surgery: deterministic Unicode typesetting, pixel audit, and honest generative reporting.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    register(sub)
    return parser


def main(argv: list[str] | None = None) -> int:
    # Avoid UnicodeEncodeError on legacy Windows consoles when reporting symbols.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    try:
        return int(args.func(args))
    except (ValueError, KeyError, OSError, RuntimeError) as exc:
        print(f"textclinic error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
