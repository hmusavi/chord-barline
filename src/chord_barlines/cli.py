"""Command-line interface."""

import argparse
import json
import sys
from dataclasses import asdict
from itertools import groupby
from pathlib import Path

from pdfplumber.utils.exceptions import PdfminerException

from .extract import NoTextError, extract_chords


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="chord-barlines")
    commands = parser.add_subparsers(dest="command", required=True)
    extract = commands.add_parser("extract", help="list chords and positions")
    extract.add_argument("pdf", type=Path)
    extract.add_argument("--json", action="store_true", help="print JSON")
    args = parser.parse_args(argv)

    try:
        result = extract_chords(args.pdf)
    except (OSError, NoTextError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except PdfminerException:
        print(f"error: cannot read {args.pdf} as a PDF", file=sys.stderr)
        return 1

    if args.json:
        data = {
            "page_sizes": result.page_sizes,
            "chords": [asdict(chord) for chord in result.chords],
        }
        print(json.dumps(data, indent=2))
    else:
        for (page, line), group in groupby(
            result.chords, key=lambda c: (c.page, c.line)
        ):
            row = "  ".join(f"{c.number}:{c.name}@{c.x0:.0f}" for c in group)
            print(f"p{page} line {line:>2}  {row}")

    for line in result.skipped:
        print(
            f"warning: page {line.page} line {line.line} looks partly like "
            "chords but was skipped",
            file=sys.stderr,
        )
    if not result.chords:
        print("warning: no chord lines found", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
