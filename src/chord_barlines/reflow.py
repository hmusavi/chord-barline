"""Keep chords with their lyrics when a page break comes between them.

A chord line at the bottom of a page whose lyric starts the next page is moved
to the top of that page. The text itself is moved, not covered up.
"""

import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from statistics import median_low

from pypdf import PageObject, PdfWriter, Transformation
from pypdf.errors import PyPdfError
from pypdf.generic import ArrayObject, ContentStream, NameObject

from .extract import Extraction, extract_chords

_TOP_MARGIN = 18  # points kept free above the moved chords
_NARROW = 15  # points; a first line this short is a page number
_SHOW = {b"Tj", b"TJ", b"'", b'"'}
_PAINT_PATH = {b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*", b"S", b"s"}
_OTHER_CONTENT = {b"Do", b"sh", b"INLINE IMAGE", b"BDC", b"BMC", b"EMC", b"DP", b"MP"}


@dataclass(frozen=True)
class _Line:
    """The box of a line of text, in points from the page's top-left."""

    x0: float
    top: float
    x1: float
    bottom: float


@dataclass(frozen=True)
class _Move:
    page: int  # where the chords are now; they go to the page after it
    top: float  # of what is moved
    bottom: float
    new_top: float  # on the next page, before that page is made taller


def keep_together(pdf_path: Path, output_path: Path, chart: Extraction) -> Extraction:
    """Move chords to their lyrics, and return the chart as it then is.

    Writes output_path only if something has to move; otherwise returns chart
    itself. The chords keep their numbers.
    """
    moves = _find_moves(chart)
    if not moves:
        return chart
    try:
        _write(pdf_path, output_path, moves)
        moved = extract_chords(output_path)
    except (PyPdfError, KeyError, ValueError, TypeError):
        moved = None
    if moved is None or not _is_as_planned(chart, moved, moves):
        output_path.unlink(missing_ok=True)  # an unusual PDF: leave it alone
        return chart
    return moved


# Finding the places


def _lines(chart: Extraction) -> dict[int, list[_Line]]:
    """The lines of each page, grouped as in extract_chords."""
    words = defaultdict(list)
    for page, *box in chart.occupied:
        words[page].append(box)
    pages = {}
    for page, boxes in words.items():
        groups: list[list] = []
        for box in sorted(boxes, key=lambda b: b[3]):
            if groups and box[3] - groups[-1][0][3] <= 3:
                groups[-1].append(box)
            else:
                groups.append([box])
        pages[page] = [
            _Line(
                min(b[0] for b in group),
                min(b[1] for b in group),
                max(b[2] for b in group),
                max(b[3] for b in group),
            )
            for group in groups
        ]
    return pages


def _find_moves(chart: Extraction) -> list[_Move]:
    pages = _lines(chart)
    chords = {(chord.page, chord.line) for chord in chart.chords}
    headings = {(m.page, m.line) for m in chart.marks} - chords
    # A line with its own bar lines or label, such as "Intro: | G | C |".
    complete = {
        (m.page, m.line) for m in chart.marks if "|" in m.text or m.text.endswith(":")
    }
    # How far below its chords a lyric normally is.
    steps = [
        pages[page][line].top - pages[page][line - 1].top
        for page, line in chords
        if line < len(pages[page]) and (page, line + 1) not in chords | headings
    ]
    if not steps:
        return []
    step = median_low(steps)

    moves = []
    for page in range(1, len(chart.page_sizes)):
        if page not in pages or page + 1 not in pages:
            continue
        number = max((line for p, line in chords if p == page), default=0)
        if not number or (page, number) in complete:
            continue
        line = pages[page][number - 1]
        below = pages[page][number:]
        # Only a footer may follow, well below the chords.
        if below and below[0].top - line.top < 2.5 * step:
            continue
        if (page, number + 1) in headings:
            continue

        header = _has_header(pages, page + 1)
        first = 2 if header else 1
        if len(pages[page + 1]) < first or (page + 1, first) in chords | headings:
            continue
        lyric = pages[page + 1][first - 1]
        if lyric.top > chart.page_sizes[page][1] / 2:
            continue  # only a footer
        top = line.top
        if (page, number - 1) in headings and top - pages[page][number - 2].top < 2.5 * step:
            top = pages[page][number - 2].top
        new_top = lyric.top - step - (line.top - top)
        if header and new_top < pages[page + 1][0].bottom:
            continue
        moves.append(_Move(page, top, line.bottom, new_top))
    return moves


def _has_header(pages: dict[int, list[_Line]], page: int) -> bool:
    """Whether the first line is a page number, or repeated on another page."""
    first = pages[page][0]
    if first.x1 - first.x0 < _NARROW:
        return True
    return any(
        abs(first.top - lines[0].top) < 1
        and abs(first.x0 - lines[0].x0) < 2
        and abs(first.x1 - lines[0].x1) < 2
        for other, lines in pages.items()
        if other != page
    )


# Moving the text


def _write(pdf_path: Path, output_path: Path, moves: list[_Move]) -> None:
    writer = PdfWriter(clone_from=pdf_path)
    strips = []
    for move in moves:  # read every page before changing any
        page = writer.pages[move.page - 1]
        following = writer.pages[move.page]
        for box in (page.mediabox, following.mediabox):
            if box.left != 0 or box.bottom != 0:
                raise ValueError("the page does not start at zero")
        if page.rotation % 360 or following.rotation % 360:
            raise ValueError("the page is rotated")
        height = float(page.mediabox.height)
        band = height - move.bottom - 1, height - move.top + 1
        strip = PageObject.create_blank_page(
            width=page.mediabox.width, height=page.mediabox.height
        )
        strip[NameObject("/Resources")] = page["/Resources"]
        strip[NameObject("/Contents")] = _filtered(page, writer, band, keep=True)
        strips.append((strip, _filtered(page, writer, band, keep=False)))

    for move, (_, rest) in zip(moves, strips, strict=True):
        writer.pages[move.page - 1].replace_contents(rest)
    for move, (strip, _) in zip(moves, strips, strict=True):
        following = writer.pages[move.page]
        rise = (
            float(following.mediabox.height) - move.new_top
            - (float(strip.mediabox.height) - move.top)
        )  # fmt: skip
        following.merge_transformed_page(strip, Transformation().translate(0, rise))
        _make_room(following, move.new_top)
    writer.write(output_path)


def _make_room(page: PageObject, content_top: float) -> None:
    """Make the page taller if the moved chords are too close to its top."""
    media, crop = page.mediabox, page.cropbox
    top = float(media.top) - content_top + _TOP_MARGIN
    if top <= float(crop.top):
        return
    crop.top = top
    page.cropbox = crop
    if float(media.top) < top:
        media.top = top
        page.mediabox = media


def _filtered(
    page: PageObject, writer: PdfWriter, band: tuple[float, float], keep: bool
) -> ContentStream:
    """The page's content with only the text in the band, or all but that text."""
    content = ContentStream(page.get_contents(), writer)
    operations = []
    matrix, stack = (1, 0, 0, 1, 0, 0), []
    line, leading = (1, 0, 0, 1, 0, 0), 0.0
    for operands, operator in content.operations:
        if operator == b"q":
            stack.append((matrix, leading))
        elif operator == b"Q" and stack:
            matrix, leading = stack.pop()
        elif operator == b"cm":
            matrix = _multiply(operands, matrix)
        elif operator == b"BT":
            line = (1, 0, 0, 1, 0, 0)
        elif operator == b"Tm":
            line = tuple(map(float, operands))
        elif operator == b"TL":
            leading = float(operands[0])
        elif operator in (b"Td", b"TD"):
            line = _multiply((1, 0, 0, 1, *operands), line)
            if operator == b"TD":
                leading = -float(operands[1])
        elif operator in (b"T*", b"'", b'"'):
            line = _multiply((1, 0, 0, 1, 0, -leading), line)

        if operator in _SHOW:
            baseline = _multiply(line, matrix)[5]
            if (band[0] <= baseline <= band[1]) != keep:
                # Drop the text but keep what the operator does to the state.
                if operator == b'"':
                    operations.append((ArrayObject([operands[0]]), b"Tw"))
                    operations.append((ArrayObject([operands[1]]), b"Tc"))
                if operator in (b"'", b'"'):
                    operations.append((ArrayObject(), b"T*"))
                continue
        elif keep and operator in _PAINT_PATH:
            operands, operator = ArrayObject(), b"n"
        elif keep and operator in _OTHER_CONTENT:
            continue
        operations.append((operands, operator))
    content.operations = operations
    return content


def _multiply(first, second) -> tuple[float, ...]:
    a, b, c, d, e, f = map(float, first)
    g, h, i, j, k, m = map(float, second)
    return (
        a * g + b * i, a * h + b * j,
        c * g + d * i, c * h + d * j,
        e * g + f * i + k, e * h + f * j + m,
    )  # fmt: skip


def _is_as_planned(before: Extraction, after: Extraction, moves: list[_Move]) -> bool:
    """Whether every chord is where it should be and no text was lost."""
    if len(before.chords) != len(after.chords) or len(before.occupied) != len(
        after.occupied
    ):
        return False
    from_page = {move.page: move for move in moves}
    for old, new in zip(before.chords, after.chords, strict=True):
        move = from_page.get(old.page)
        moved = move is not None and old.top >= move.top - 1 and old.bottom <= move.bottom + 1
        if new.name != old.name or new.page != old.page + moved:
            return False
        if not math.isclose(new.x0, old.x0, abs_tol=0.5):
            return False
    return True
