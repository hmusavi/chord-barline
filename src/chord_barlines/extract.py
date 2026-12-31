"""Find chord symbols and their positions in a chord-and-lyrics PDF."""

import re
from dataclasses import dataclass
from pathlib import Path

import pdfplumber

_CHORD = re.compile(
    r"""
    [A-G][#b]?                                      # root
    (?:maj|min|dim|aug|sus|add|omit|no|m|M|[+\-°øΔ])?  # quality
    (?:maj|min|dim|aug|sus|add|omit|no|M|[#b+\-]?\d{1,2}|/\d{1,2}
       |\((?:maj|sus|add|omit|no|[#b+\-]?\d{1,2}|,)+\))*  # extensions
    (?:/[A-G][#b]?)?                                # bass note
    \*?                                             # footnote mark
    """,
    re.VERBOSE,
)

# Tokens that may share a line with chords without making it a lyric line.
_IGNORED = re.compile(
    r"""
    [|:\-–—/%.,()\[\]]+                             # bar lines, dashes, slashes
    | \(?(?:x\d+|\d+x)\)?                           # repeats: x2, (2x)
    | N\.?C\.?                                      # no chord
    | \S+:                                          # labels: "Intro:"
    | \[?(?:intro|verse|chorus|bridge|outro|solo|interlude|instrumental)\]?
    """,
    re.VERBOSE | re.IGNORECASE,
)

# A line holding nothing but a section heading, such as "[Verse 2]".
_SECTION = re.compile(
    r"\[?(?:intro|verse|pre-?chorus|chorus|refrain|bridge|solo|interlude"
    r"|instrumental|outro|coda|ending)\s*\d*\]?:?",
    re.IGNORECASE,
)

_LINE_TOLERANCE = 3  # points


class NoTextError(ValueError):
    """The PDF has no text layer (probably a scan)."""


@dataclass(frozen=True)
class Chord:
    """A chord symbol. Coordinates are points from the page's top-left."""

    number: int  # 1-based, in reading order through the whole chart
    name: str
    page: int  # 1-based
    line: int  # 1-based among the page's text lines, lyrics included
    x0: float
    x1: float
    top: float
    bottom: float


@dataclass(frozen=True)
class Mark:
    """A section heading, or a non-chord mark on a chord line ("|", "x2")."""

    text: str
    page: int
    line: int
    x0: float


@dataclass(frozen=True)
class SkippedLine:
    """A line that looked partly like chords but was not used."""

    page: int
    line: int
    top: float


@dataclass(frozen=True)
class Extraction:
    page_sizes: list[tuple[float, float]]  # (width, height) of each page
    chords: list[Chord]
    skipped: list[SkippedLine]
    marks: list[Mark]
    content_start: tuple[float, float]  # left and top of what is on page 1
    heading: str  # text above the first chord line of page 1
    # (page, left, top, right, bottom) of each word, to find free space
    occupied: list[tuple[int, float, float, float, float]]


def _content_start(page) -> tuple[float, float]:
    """The left edge of the text and the top of everything on the page."""
    items = [
        item
        for item in [*page.chars, *page.images, *page.rects, *page.curves, *page.lines]
        if item["bottom"] - item["top"] < page.height / 2  # not a background
        and item["bottom"] > 0
    ]
    top = min((item["top"] for item in items), default=float(page.height))
    left = min((char["x0"] for char in page.chars), default=0)
    return round(float(left), 2), round(float(max(top, 0)), 2)


def parse_chord(token: str) -> str | None:
    """Return the normalised chord name, or None if token is not a chord."""
    name = token.replace("♯", "#").replace("♭", "b")
    if (name[:1], name[-1:]) in {("[", "]"), ("(", ")")}:
        name = name[1:-1]
    return name.rstrip("*") if _CHORD.fullmatch(name) else None


def _group_lines(words: list[dict]) -> list[list[dict]]:
    """Group words into lines, top to bottom, each sorted left to right."""
    lines: list[list[dict]] = []
    for word in sorted(words, key=lambda w: w["bottom"]):
        if lines and word["bottom"] - lines[-1][0]["bottom"] <= _LINE_TOLERANCE:
            lines[-1].append(word)
        else:
            lines.append([word])
    return [sorted(line, key=lambda w: w["x0"]) for line in lines]


def extract_chords(pdf_path: str | Path) -> Extraction:
    """Extract every chord that sits on a chord line.

    A line counts as a chord line only if everything on it is a chord or an
    ignorable mark. This keeps lyric words such as "A" and "Am" out.
    """
    page_sizes: list[tuple[float, float]] = []
    chords: list[Chord] = []
    skipped: list[SkippedLine] = []
    marks: list[Mark] = []
    found_text = False
    content_start = (0.0, 0.0)
    heading: list[str] = []
    occupied: list[tuple[int, float, float, float, float]] = []

    with pdfplumber.open(pdf_path) as pdf:
        for page_no, page in enumerate(pdf.pages, start=1):
            page_sizes.append((float(page.width), float(page.height)))
            words = page.extract_words()
            occupied += [
                (page_no, *(round(word[side], 2) for side in ("x0", "top", "x1", "bottom")))
                for word in words
            ]
            lines = _group_lines(words)
            if page_no == 1:
                content_start = _content_start(page)
            found_text = found_text or bool(lines)

            for line_no, line in enumerate(lines, start=1):
                text = " ".join(word["text"] for word in line)
                if page_no == 1 and not chords:
                    heading.append(text)
                if _SECTION.fullmatch(text):
                    x0 = round(line[0]["x0"], 2)
                    marks.append(Mark(text, page_no, line_no, x0))
                    continue
                parsed = [(word, parse_chord(word["text"])) for word in line]
                hits = [(word, name) for word, name in parsed if name]
                misses = [
                    word
                    for word, name in parsed
                    if not name and not _IGNORED.fullmatch(word["text"])
                ]
                if misses:
                    if len(hits) >= 2 and len(hits) >= len(misses):
                        top = round(min(w["top"] for w in line), 2)
                        skipped.append(SkippedLine(page_no, line_no, top))
                    continue
                if hits:
                    marks += [
                        Mark(word["text"], page_no, line_no, round(word["x0"], 2))
                        for word, name in parsed
                        if not name
                    ]
                for word, name in hits:
                    chords.append(
                        Chord(
                            number=len(chords) + 1,
                            name=name,
                            page=page_no,
                            line=line_no,
                            x0=round(word["x0"], 2),
                            x1=round(word["x1"], 2),
                            top=round(word["top"], 2),
                            bottom=round(word["bottom"], 2),
                        )
                    )

    if not found_text:
        raise NoTextError("no selectable text found; the PDF may be a scan")
    return Extraction(
        page_sizes, chords, skipped, marks, content_start, "\n".join(heading), occupied
    )
