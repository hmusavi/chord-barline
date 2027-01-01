"""Enlarge the text of a finished chart, and add a footer.

The chart is cut into blocks between its lines, never between chords and their
lyric. The blocks are enlarged and laid out on pages of the original size.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from statistics import median_low

import pypdfium2
from PIL import Image
from pypdf import PageObject, PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    FloatObject,
    NameObject,
)

from .clean import FOOTER
from .draw import _FONTS, BarListError, Entry, TempoMark, _text_width
from .extract import Extraction
from .reflow import _lines

SIZES = range(100, 161, 10)  # percent

_SCALE = 2  # pixels per point when looking for free space
_SIDE_MARGIN = 30  # points, unless the chart's own margin is smaller
_RIGHT_MARGIN = 18
_TOP_MARGIN = 30
_BOTTOM_MARGIN = 36  # leaves room for the footer
_MAX_GAP = 30  # points between blocks, before enlarging
_FOOTER_SIZE = 8
_FOOTER_BASELINE = 14  # points from the bottom of the page


@dataclass(frozen=True)
class Layout:
    text_size: int = 100  # percent of the original
    page_numbers: bool = False

    def __post_init__(self):
        if not SIZES[0] <= self.text_size <= SIZES[-1]:
            raise ValueError(f"the text size must be {SIZES[0]} to {SIZES[-1]} percent")


@dataclass(frozen=True)
class _Block:
    """Part of a page, in PDF points (measured upwards)."""

    page: int  # 1-based
    left: float
    right: float
    bottom: float
    top: float
    fixed: bool = False  # holds chords, a lyric or a heading
    new_part: bool = False  # starts with a heading, or is not part of the song

    @property
    def height(self) -> float:
        return self.top - self.bottom


@dataclass(frozen=True)
class _Placed:
    block: _Block
    scale: float
    dx: float
    dy: float


@dataclass
class _Page:
    """A page as an image, with its blocks."""

    number: int
    image: Image.Image  # black, with white wherever something is printed
    left: float
    top: float
    keep: list[tuple[float, float]] = field(default_factory=list)  # (bottom, top)
    chord_tops: list[float] = field(default_factory=list)
    heading_tops: list[float] = field(default_factory=list)
    blocks: list[_Block] = field(default_factory=list)

    def runs(self, box=None, columns=False) -> list[tuple[float, float]]:
        """The printed (bottom, top), or (left, right), spans within a box."""
        area = self._pixels(box) if box else (0, 0, *self.image.size)
        if area[0] >= area[2] or area[1] >= area[3]:
            return []
        flags = self.image.crop(area).getprojection()[0 if columns else 1]
        spans, start = [], None
        for index, flag in enumerate([*flags, 0]):
            if flag and start is None:
                start = index
            elif not flag and start is not None:
                spans.append((start, index))
                start = None
        if columns:
            x = self.left + area[0] / _SCALE
            return [(x + a / _SCALE, x + b / _SCALE) for a, b in spans]
        y = self.top - area[1] / _SCALE
        return [(y - b / _SCALE, y - a / _SCALE) for a, b in spans]

    def _pixels(self, box) -> tuple[int, int, int, int]:
        left, right, bottom, top = box
        width, height = self.image.size
        return (
            max(0, round((left - self.left) * _SCALE)),
            max(0, round((self.top - top) * _SCALE)),
            min(width, round((right - self.left) * _SCALE)),
            min(height, round((self.top - bottom) * _SCALE)),
        )

def apply_layout(
    paths: list[Path], chart: Extraction, bars: Iterable[Entry], layout: Layout
) -> None:
    """Change finished copies of a chart in place, all in the same way.

    The last path must have everything on it that the others have.
    """
    if layout.text_size != 100:
        pages = _read_pages(paths[-1], chart, bars)
        placed = _arrange(pages, chart, layout.text_size / 100)
        for path in paths:
            _write(path, placed, chart.page_sizes[0])
    footers = _footers(paths[-1], layout.page_numbers)
    for path in paths:
        _add_footers(path, footers)


# Finding the blocks


def _render(path: Path) -> list[_Page]:
    pages = []
    document = pypdfium2.PdfDocument(path)
    try:
        for number, page in enumerate(document, start=1):
            left, _, _, top = page.get_cropbox()
            grey = page.render(scale=_SCALE).to_pil().convert("L")
            histogram = grey.histogram()
            paper = histogram.index(max(histogram))
            ink = grey.point([255 * (abs(v - paper) > 12) for v in range(256)])
            pages.append(_Page(number, ink, left, top))
    finally:
        document.close()
    return pages


def _read_pages(path: Path, chart: Extraction, bars: Iterable[Entry]) -> list[_Page]:
    for number, page in enumerate(PdfReader(path).pages, start=1):
        if page.rotation % 360:
            raise BarListError(
                f"page {number} is rotated, so the text cannot be enlarged"
            )
    pages = _render(path)
    lines = _lines(chart)
    chord_lines = {(c.page, c.line) for c in chart.chords}
    headings = {(m.page, m.line) for m in chart.marks} - chord_lines
    tempos = {b.chord for b in bars if isinstance(b, TempoMark)}
    with_tempo = {(c.page, c.line) for c in chart.chords if c.number in tempos}
    for page in pages:
        height = chart.page_sizes[page.number - 1][1]
        own = lines.get(page.number, [])
        for index, line in enumerate(own):
            place = page.number, index + 1
            if place not in chord_lines | headings:
                continue
            # A tempo is printed up to 13 points above its chord.
            top, bottom = line.top - 13 * (place in with_tempo), line.bottom
            if place in chord_lines:
                # Just above the chord number, which is a little higher.
                page.chord_tops.append(height - top + 1.6)
            else:
                page.heading_tops.append(height - top)
            if index + 1 < len(own):
                after = page.number, index + 2
                gap = own[index + 1].top - line.bottom
                near = 40 if place in headings else 2 * (line.bottom - line.top)
                lyric = after not in chord_lines | headings
                if gap < near and (lyric or place in headings):
                    bottom = own[index + 1].bottom
            page.keep.append((height - bottom, height - top))
        _cut(page)
    return pages


def _cut(page: _Page) -> None:
    """Fill page.blocks, from the top down."""
    spans: list[tuple[float, float]] = []
    for bottom, top in page.runs():
        middle = (spans[-1][0] + top) / 2 if spans else 0
        if spans and any(low < middle < high for low, high in page.keep):
            spans[-1] = bottom, spans[-1][1]
        else:
            spans.append((bottom, top))

    width = page.image.width / _SCALE
    for bottom, top in spans:
        cuts = [top]
        if top - bottom > 80:  # tightly set lines: cut between them anyway
            cuts += [
                y
                for y in sorted(page.chord_tops, reverse=True)
                if bottom + 5 < y < top - 5
                and not any(low + 2.5 < y < high - 2.5 for low, high in page.keep)
            ]
        for high, low in zip(cuts, [*cuts[1:], bottom], strict=True):
            columns = page.runs((page.left, page.left + width, low, high), columns=True)
            if columns:
                fixed = any(a < high and b > low for a, b in page.keep)
                new_part = not fixed or any(abs(y - high) < 6 for y in page.heading_tops)
                page.blocks.append(
                    _Block(
                        page.number, columns[0][0], columns[-1][1], low, high, fixed, new_part
                    )
                )


# Placing the blocks


def _arrange(pages: list[_Page], chart: Extraction, zoom: float) -> list[list[_Placed]]:
    """Where everything goes, for each new page."""
    width, height = chart.page_sizes[0]
    ceiling, floor = height - _TOP_MARGIN, _BOTTOM_MARGIN
    text_left = min(
        (b.left for page in pages for b in page.blocks if b.fixed),
        default=_SIDE_MARGIN,
    )
    margin = min(_SIDE_MARGIN, max(text_left, 6))
    gaps = [
        above.bottom - below.top
        for page in pages
        for above, below in zip(page.blocks, page.blocks[1:])
        if above.fixed and below.fixed
    ]
    usual_gap = median_low(gaps) if gaps else 6

    result: list[list[_Placed]] = [[]]
    y = ceiling
    for page in pages:
        previous = None
        for block in page.blocks:
            if previous:
                gap = previous.bottom - block.top
            else:  # where a page of the original began
                gap = max(usual_gap, 14) if block.new_part else usual_gap
            gap = min(max(gap, 0), _MAX_GAP) * zoom
            base = block.left if block.left < text_left - 8 else text_left
            scale = min(
                zoom,
                (width - _RIGHT_MARGIN - margin) / (block.right - base),
                (ceiling - floor) / block.height,
            )
            if y == ceiling:
                gap = 0
            elif y - gap - block.height * scale < floor - 0.01:
                result.append([])
                y, gap = ceiling, 0
            top = y - gap
            result[-1].append(
                _Placed(block, scale, margin - base * scale, top - block.top * scale)
            )
            y = top - block.height * scale
            previous = block
    return [_joined(items) for items in result if items]


def _joined(items: list[_Placed]) -> list[_Placed]:
    """Join neighbours that move together, so that no cut shows."""
    joined: list[_Placed] = []
    for item in items:
        last = joined[-1] if joined else None
        if (
            last
            and last.block.page == item.block.page
            and max(
                abs(last.scale - item.scale),
                abs(last.dx - item.dx),
                abs(last.dy - item.dy),
            )
            < 0.01
        ):
            block = replace(
                last.block,
                left=min(last.block.left, item.block.left),
                right=max(last.block.right, item.block.right),
                bottom=item.block.bottom,
            )
            joined[-1] = replace(last, block=block)
        else:
            joined.append(item)
    return joined


# Writing


def _write(path: Path, pages: list[list[_Placed]], size: tuple[float, float]) -> None:
    reader = PdfReader(path)
    writer = PdfWriter()
    if reader.metadata:
        writer.add_metadata(reader.metadata)
    forms = {}
    for items in pages:
        page = writer.add_blank_page(*size)
        commands, used = [], DictionaryObject()
        for item in items:
            block = item.block
            if block.page not in forms:
                forms[block.page] = _as_form(reader.pages[block.page - 1], writer)
            name = NameObject(f"/Page{block.page}")
            used[name] = forms[block.page]
            commands.append(
                f"q {item.scale:.4f} 0 0 {item.scale:.4f} {item.dx:.3f} {item.dy:.3f} cm "
                f"{block.left - 0.5:.2f} {block.bottom - 0.25:.2f} "
                f"{block.right - block.left + 1:.2f} {block.height + 0.5:.2f} re W n "
                f"{name} Do Q"
            )
        stream = DecodedStreamObject()
        stream.set_data("\n".join(commands).encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"): used})
    writer.write(path)


def _as_form(page: PageObject, writer: PdfWriter):
    """The page as a drawing that can be placed several times."""
    form = DecodedStreamObject()
    content = page.get_contents()
    form.set_data(content.get_data() if content is not None else b"")
    form[NameObject("/Type")] = NameObject("/XObject")
    form[NameObject("/Subtype")] = NameObject("/Form")
    form[NameObject("/BBox")] = ArrayObject(FloatObject(v) for v in page.cropbox)
    owner = page
    while "/Resources" not in owner and "/Parent" in owner:
        owner = owner["/Parent"].get_object()
    resources = owner.get("/Resources", DictionaryObject()).get_object()
    form[NameObject("/Resources")] = resources.clone(writer)
    if "/Group" in page:
        form[NameObject("/Group")] = page["/Group"].clone(writer)
    return writer._add_object(form.flate_encode())


def _footers(path: Path, page_numbers: bool) -> list[tuple[str, float, float]]:
    """The (text, x, y) of each page's footer: at the bottom, where there is room."""
    pages = _render(path)
    spots = []
    for page in pages:
        text = FOOTER
        if page_numbers:
            text += f"   \u2022   {page.number} / {len(pages)}"
        length = _text_width("/Num", _FOOTER_SIZE, text)
        width = page.image.width / _SCALE
        y = page.top - page.image.height / _SCALE + _FOOTER_BASELINE
        choices = [(width - length) / 2, width - 30 - length, 30]
        free = (
            x
            for x in choices
            if not page.runs((page.left + x - 3, page.left + x + length + 3, y - 3, y + 9))
        )
        spots.append((text, page.left + next(free, choices[0]), y))
    return spots


def _add_footers(path: Path, footers: list[tuple[str, float, float]]) -> None:
    writer = PdfWriter(clone_from=path)
    for page, (text, x, y) in zip(writer.pages, footers, strict=True):
        if page.rotation % 360:
            continue  # it would be printed sideways
        stream = DecodedStreamObject()
        stream.set_data(
            f"BT 0.3 g /Num {_FOOTER_SIZE} Tf {x:.2f} {y:.2f} Td "
            f"<{text.encode('cp1252').hex()}> Tj ET".encode()
        )
        overlay = PageObject.create_blank_page(width=1, height=1)
        overlay.mediabox = overlay.cropbox = overlay.trimbox = page.mediabox
        overlay[NameObject("/Contents")] = stream
        overlay[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): _FONTS})
        page.merge_page(overlay)
    writer.write(path)
