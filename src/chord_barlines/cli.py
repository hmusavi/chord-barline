"""Command-line interface."""

import argparse
import json
import sys
from dataclasses import asdict
from itertools import groupby
from pathlib import Path

from pdfplumber.utils.exceptions import PdfminerException
from pypdf.errors import PyPdfError

from .draw import (
    Bar,
    BarListError,
    Details,
    DetailsError,
    draw_bars,
    number_chords,
    parse_bar_list,
)
from .extract import Extraction, NoTextError, extract_chords


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="chord-barlines")
    commands = parser.add_subparsers(dest="command", required=True)
    extract = commands.add_parser("extract", help="list chords and positions")
    extract.add_argument("pdf", type=Path)
    extract.add_argument("--json", action="store_true", help="print JSON")
    draw = commands.add_parser("draw", help="draw bar lines on a copy of the chart")
    draw.add_argument("pdf", type=Path)
    draw.add_argument("bars", type=Path, help="text file listing the bar lines")
    draw.add_argument(
        "-o", "--output", type=Path, help="default: <chart>-bars.pdf beside the chart"
    )
    details = draw.add_argument_group("details to print at the top")
    details.add_argument("--song", default="")
    details.add_argument("--artist", default="")
    details.add_argument("--key", default="", help='such as "A major"')
    details.add_argument("--tempo", default="", help='such as 120, 96-120 or "dotted quarter = 60"')
    details.add_argument("--time", default="", help="such as 4/4")
    number = commands.add_parser(
        "number", help="write a copy of the chart with the chord numbers on it"
    )
    number.add_argument("pdf", type=Path)
    number.add_argument(
        "-o", "--output", type=Path, help="default: <chart>-numbered.pdf"
    )
    commands.add_parser("app", help="open the chat app in a browser")
    args = parser.parse_args(argv)

    if args.command == "app":
        print(
            "Starting the app. Your browser will open in a few seconds.\n"
            "Keep this window open. To stop the app, press Ctrl+C here.",
            flush=True,
        )
        from .app import launch  # slow to import

        launch()
        return 0

    try:
        result = extract_chords(args.pdf)
        if args.command == "draw":
            return _draw(args, result)
        if args.command == "number":
            return _number(args, result)
    except UnicodeDecodeError:
        print(f"error: {args.bars} is not a UTF-8 text file", file=sys.stderr)
        return 1
    except (OSError, NoTextError, BarListError, DetailsError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except (PdfminerException, PyPdfError):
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


def _number(args: argparse.Namespace, chart: Extraction) -> int:
    output = args.output or args.pdf.with_name(f"{args.pdf.stem}-numbered.pdf")
    number_chords(args.pdf, output, chart)
    print(f"wrote {output} ({len(chart.chords)} chords)")
    return 0


def _draw(args: argparse.Namespace, chart: Extraction) -> int:
    bars = parse_bar_list(args.bars.read_text(encoding="utf-8-sig"))
    output = args.output or args.pdf.with_name(f"{args.pdf.stem}-bars.pdf")
    details = Details(args.song, args.artist, args.key, args.tempo, args.time)
    draw_bars(args.pdf, output, bars, chart, details)
    print(f"wrote {output} ({sum(isinstance(bar, Bar) for bar in bars)} bar lines)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
