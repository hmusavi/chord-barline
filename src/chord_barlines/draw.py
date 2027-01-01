"""Draw bar lines, song details or chord numbers on a copy of a chart."""

import math
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from pdfminer.fontmetrics import FONT_METRICS
from pypdf import PageObject, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from .extract import Extraction

_ENTRY = re.compile(r"(\d+)(?:\+(\d+(?:\.\d+)?)|=(\d{1,3}))?", re.ASCII)
_GAP = 3  # points between a bar line and the chord after it
_LINE_WIDTH = 1  # points
_NUMBER_SIZE = 6  # points
_NUMBER_COLOUR = "0.76 0.25 0.05"  # orange, as red, green and blue
_TITLE_SIZE = 13  # points
_DETAILS_SIZE = 9.5  # points
_TEMPO_SIZE = 8  # points, for tempo changes within the chart
_PAGE_MARGIN = 18  # points kept free above the details

_TEMPO = re.compile(
    r"(?:(?P<dotted>dotted )?(?P<beat>half|quarter|eighth) ?= ?)?"
    r"(?P<low>\d+)(?: ?(?:-|\u2013|to) ?(?P<high>\d+))?(?: ?bpm)?",
    re.ASCII | re.IGNORECASE,
)
_NOTES = {"half": "\U0001d15e", "quarter": "\u2669", "eighth": "\u266a"}
# Helvetica has no notes, so they are drawn, in units of the font size.
_NOTE_WIDTH = 0.5
_HEAD = (
    "q 0.94 0.34 -0.34 0.94 0.2 0.15 cm 0.17 0 m 0.17 0.066 0.094 0.12 0 0.12 c "
    "-0.094 0.12 -0.17 0.066 -0.17 0 c -0.17 -0.066 -0.094 -0.12 0 -0.12 c "
    "0.094 -0.12 0.17 -0.066 0.17 0 c h {paint} Q "
)
_STEM = "0.32 0.19 0.045 0.76 re f "
_FLAG = (
    "0.34 0.95 m 0.36 0.76 0.6 0.7 0.48 0.4 c 0.52 0.6 0.4 0.64 0.34 0.68 c h f "
)
_NOTE_SHAPES = {
    _NOTES["half"]: _HEAD.format(paint="0.06 w S") + _STEM,
    _NOTES["quarter"]: _HEAD.format(paint="f") + _STEM,
    _NOTES["eighth"]: _HEAD.format(paint="f") + _STEM + _FLAG,
}


def _font(name: str) -> DictionaryObject:
    return DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject(name),
            NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
        }
    )


_FONTS = DictionaryObject(
    {
        NameObject("/Num"): _font("/Helvetica"),
        NameObject("/Bold"): _font("/Helvetica-Bold"),
    }
)


class BarListError(ValueError):
    """The bar list is malformed or does not fit the chart."""


class DetailsError(ValueError):
    """The song details cannot be printed."""


@dataclass(frozen=True)
class Details:
    """What to print at the top of the chart. Empty values are left out."""

    song: str = ""
    artist: str = ""
    key: str = ""  # key or scale, such as "A major"
    tempo: str = ""  # such as "96", "96-120", "dotted quarter = 60" or "Slowly"
    time_signature: str = ""

    def lines(self, heading: str = "") -> list[tuple[str, float, str]]:
        """The (font, size, text) of each line to print.

        The song and artist are left out if the chart's own heading has both.
        """
        lines = []
        names = [name.strip() for name in (self.song, self.artist) if name.strip()]
        if names and not all(_letters(name) in _letters(heading) for name in names):
            lines.append(("/Bold", _TITLE_SIZE, " \u2013 ".join(names)))
        facts = {
            "Key": self.key.strip(),
            "Tempo": _tempo_sign(self.tempo.strip()),
            "Time": self.time_signature.strip(),
        }
        text = "   \u2022   ".join(f"{k}: {v}" for k, v in facts.items() if v)
        if text:
            lines.append(("/Num", _DETAILS_SIZE, text))
        return lines


def _tempo_sign(tempo: str) -> str:
    """The tempo as "note = number". A bare number counts quarter notes."""
    match = _TEMPO.fullmatch(tempo.replace("\u2669", "quarter"))
    if not match:
        return tempo
    note = _NOTES[(match["beat"] or "quarter").lower()]
    dot = "\u00b7" if match["dotted"] else ""
    high = f"\u2013{match['high']}" if match["high"] else ""
    return f"{note}{dot} = {match['low']}{high}"


def _letters(text: str) -> str:
    return "".join(char for char in text.casefold() if char.isalnum())


@dataclass(frozen=True)
class Bar:
    """One entry of the bar list."""

    chord: int  # chord number, as printed by "extract"
    offset: float | None = None  # points right of the chord's left edge
    source_line: int = 0  # line in the list file, for error messages

    @property
    def key(self) -> tuple:
        """Entries with the same key replace each other. Sorts in chart order."""
        return self.chord, self.offset is not None, self.offset or 0

    def __str__(self) -> str:
        return f"{self.chord}" if self.offset is None else f"{self.chord}+{self.offset:g}"


@dataclass(frozen=True)
class TempoMark:
    """A bar-list entry for a new tempo, in the beat of the tempo at the top."""

    chord: int  # the first chord at this tempo
    speed: int
    source_line: int = 0

    @property
    def key(self) -> tuple:
        return self.chord, -1, 0

    def __str__(self) -> str:
        return f"{self.chord}={self.speed}"


Entry = Bar | TempoMark


@dataclass(frozen=True)
class BarLine:
    """A vertical line. Coordinates are points from the page's top-left."""

    page: int  # 1-based
    x: float
    top: float
    bottom: float


def parse_bar_list(text: str) -> list[Entry]:
    """Parse entries separated by spaces, commas or newlines.

    "5" is a bar line just before chord 5; "5+40" is one 40 points to the
    right of chord 5's left edge. "5=120" is a new tempo from chord 5 on.
    "#" starts a comment.
    """
    bars = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        for entry in line.split("#")[0].replace(",", " ").split():
            match = _ENTRY.fullmatch(entry)
            if not match:
                raise BarListError(
                    f'line {line_no}: "{entry}" is not a chord number '
                    'such as "5" or "5+40", or a tempo such as "5=120"'
                )
            if match[3]:
                bars.append(TempoMark(int(match[1]), int(match[3]), line_no))
                continue
            offset = float(match[2]) if match[2] else None
            bars.append(Bar(int(match[1]), offset, line_no))
    if not bars:
        raise BarListError("the bar list is empty")
    return bars


def place_bars(bars: list[Entry], chart: Extraction) -> list[BarLine]:
    """Work out where each bar line goes, at the height of its chord.

    Tempo changes are only checked.
    """
    placed = []
    for bar in bars:
        if not 1 <= bar.chord <= len(chart.chords):
            raise BarListError(
                f"line {bar.source_line}: there is no chord {bar.chord}; "
                f"the chart has {len(chart.chords)} chords"
            )
        if isinstance(bar, TempoMark):
            continue
        chord = chart.chords[bar.chord - 1]
        if bar.offset is not None:
            x = chord.x0 + bar.offset
        else:
            gap = _GAP
            if bar.chord > 1:
                previous = chart.chords[bar.chord - 2]
                if (previous.page, previous.line) == (chord.page, chord.line):
                    # Between tightly spaced chords, use the middle of the gap.
                    gap = min(gap, (chord.x0 - previous.x1) / 2)
            x = chord.x0 - gap
        placed.append(BarLine(chord.page, x, chord.top, chord.bottom))
    return placed


def draw_bars(
    pdf_path: Path,
    output_path: Path,
    bars: list[Entry],
    chart: Extraction,
    details: Details = Details(),
) -> None:
    """Write a copy of the PDF with the bar list and song details added.

    chart must be the result of extract_chords for the same PDF.
    """
    commands = defaultdict(list)
    lines = place_bars(bars, chart)
    for line in lines:
        height = chart.page_sizes[line.page - 1][1]
        # PDF measures upwards from the bottom.
        commands[line.page].append(
            f"0 G {_LINE_WIDTH} w {line.x:.2f} {height - line.top:.2f} m "
            f"{line.x:.2f} {height - line.bottom:.2f} l S"
        )
    for mark in bars:
        if isinstance(mark, TempoMark):
            page, command = _tempo_change(mark, chart, lines, details)
            commands[page] += command
    positions = [(line.page, line.x) for line in lines]
    _write_copy(pdf_path, output_path, commands, positions, chart, details)


def _tempo_change(
    mark: TempoMark, chart: Extraction, lines: list[BarLine], details: Details
) -> tuple[int, list[str]]:
    """The page, and commands that print the tempo in free space by its chord."""
    match = _TEMPO.fullmatch(details.tempo.strip().replace("\u2669", "quarter"))
    beat = f"{match['dotted'] or ''}{match['beat']} = " if match and match["beat"] else ""
    text = _tempo_sign(f"{beat}{mark.speed}")
    width, height = _text_width("/Bold", _TEMPO_SIZE, text), _TEMPO_SIZE
    chord = chart.chords[mark.chord - 1]
    taken = [box[1:] for box in chart.occupied if box[0] == chord.page]
    # Room for the numbers in the numbered copy.
    taken += [
        (c.x1, c.top, c.x1 + 3.5 * len(str(c.number)), c.top + _NUMBER_SIZE)
        for c in chart.chords
        if c.page == chord.page
    ]
    taken += [(b.x, b.top, b.x, b.bottom) for b in lines if b.page == chord.page]
    page_width = chart.page_sizes[chord.page - 1][0]

    def is_free(x: float, top: float) -> bool:
        return 5 <= x <= page_width - 5 - width and not any(
            x - 1 < right
            and left < x + width + 1
            and top + 1 < bottom
            and up < top + height
            for left, up, right, bottom in taken
        )

    above = chord.top - height
    beside = chord.top + (chord.bottom - chord.top - height) / 2
    # Above the chord, or above and just right of a section heading.
    choices = [
        (chord.x0 + step, above - lift) for step in range(0, 40, 6) for lift in (0, 5)
    ]
    choices += [(chord.x0 - width - 6, beside), (chord.x1 + 14, beside)]
    x, top = next((c for c in choices if is_free(*c)), choices[0])
    y = chart.page_sizes[chord.page - 1][1] - top - height * 0.9
    return chord.page, _text_with_notes("/Bold", _TEMPO_SIZE, x, y, text)


def number_chords(pdf_path: Path, output_path: Path, chart: Extraction) -> None:
    """Write a copy of the PDF with its number at the top right of each chord."""
    commands = defaultdict(list)
    for chord in chart.chords:
        height = chart.page_sizes[chord.page - 1][1]
        x = chord.x1 + 0.5
        y = height - chord.top - _NUMBER_SIZE * 0.6
        commands[chord.page].append(
            f"BT {_NUMBER_COLOUR} rg /Num {_NUMBER_SIZE} Tf "
            f"{x:.2f} {y:.2f} Td ({chord.number}) Tj ET"
        )
    _write_copy(pdf_path, output_path, commands)


def _write_copy(
    pdf_path: Path,
    output_path: Path,
    commands: dict[int, list[str]],
    positions: Iterable[tuple[int, float]] = (),
    chart: Extraction | None = None,
    details: Details = Details(),
) -> None:
    """Copy the PDF, adding drawing commands to pages (numbered from 1).

    positions are (page, x) pairs that must lie on the page.
    """
    if output_path.resolve() == pdf_path.resolve():
        raise BarListError("the output must not be the original chart")

    writer = PdfWriter(clone_from=pdf_path)
    for page_no, x in positions:
        box = writer.pages[page_no - 1].mediabox
        if not box.left <= x <= box.right:
            raise BarListError(f"a bar line on page {page_no} would fall off the page")
    if chart and (title := details.lines(chart.heading)):
        commands[1] = commands.get(1, []) + _add_title(writer.pages[0], title, chart)
    for page_no, page_commands in commands.items():
        page = writer.pages[page_no - 1]
        if page.rotation % 360:
            raise BarListError(f"page {page_no} is rotated, which is not supported")
        box = page.mediabox
        stream = DecodedStreamObject()
        stream.set_data("\n".join(page_commands).encode("ascii"))
        overlay = PageObject.create_blank_page(width=box.width, height=box.height)
        overlay.mediabox = overlay.cropbox = overlay.trimbox = box
        overlay[NameObject("/Contents")] = stream
        overlay[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): _FONTS}
        )
        page.merge_page(overlay)

    writer.write(output_path)


def _add_title(
    page: PageObject, title: list[tuple[str, float, str]], chart: Extraction
) -> list[str]:
    """Commands that print the title above everything else on the page.

    If the top margin is too small, the page is made taller to fit.
    """
    box = page.cropbox
    left, content_top = chart.content_start
    free = float(box.top) - (chart.page_sizes[0][1] - content_top)
    needed = _PAGE_MARGIN + sum(size * 1.35 for _, size, _ in title) + 10
    top = float(box.top) + max(0, math.ceil(needed - free))
    if needed > free:
        box.top = top
        page.cropbox = box
        if page.mediabox.top < top:
            media = page.mediabox
            media.top = top
            page.mediabox = media

    room = float(box.right) - left - _PAGE_MARGIN
    commands, y = [], top - _PAGE_MARGIN
    for font, size, text in title:
        text = text.replace("\u266f", "#").replace("\u266d", "b")
        try:
            re.sub(f"[{''.join(_NOTE_SHAPES)}]", "", text).encode("cp1252")
        except UnicodeEncodeError as error:
            raise DetailsError(
                f'"{error.object[error.start]}" cannot be printed; use Latin letters'
            ) from error
        # Helvetica averages about 0.56 of its size per character.
        fitted = min(size, room / (0.56 * len(text)))
        y -= size
        commands += _text_with_notes(font, fitted, left, y, text)
        y -= size * 0.35
    return commands


def _text_with_notes(
    font: str, size: float, x: float, y: float, text: str
) -> list[str]:
    """Commands that print one line, drawing any notes in it."""
    commands = []
    for piece in re.split(f"([{''.join(_NOTE_SHAPES)}])", text):
        if piece in _NOTE_SHAPES:
            commands.append(
                f"q 0 g 0 G {size:.2f} 0 0 {size:.2f} {x:.2f} {y:.2f} cm "
                f"{_NOTE_SHAPES[piece]}Q"
            )
        elif piece:
            commands.append(
                f"BT 0 g {font} {size:.2f} Tf {x:.2f} {y:.2f} Td "
                f"<{piece.encode('cp1252').hex()}> Tj ET"
            )
        x += _text_width(font, size, piece)
    return commands


def _text_width(font: str, size: float, text: str) -> float:
    widths = FONT_METRICS[str(_FONTS[font]["/BaseFont"])[1:]][1]
    return size * sum(
        _NOTE_WIDTH if char in _NOTE_SHAPES else widths.get(char, 556) / 1000
        for char in text
    )
