"""Turn sheet music into something Claude can read.

MusicXML and MIDI are read here, and only bars, beats and harmony are passed on.
PDFs and pictures are passed on as they are, including any lyrics on the page.
"""

import base64
import io
import re
import warnings
from dataclasses import dataclass
from pathlib import Path

import pypdfium2
from PIL import Image, ImageOps

NOTATION = {".mxl", ".musicxml", ".xml", ".mid", ".midi"}
PICTURES = {".jpg", ".jpeg", ".png", ".webp"}
FORMATS = sorted(NOTATION | PICTURES | {".pdf"})

_MAX_PDF_PAGES = 50
_MAX_BYTES = 20_000_000  # all pages together; the API accepts 32 MB once encoded
_MAX_PICTURE_SIDE = 2500  # pixels


class ScoreError(ValueError):
    """The score cannot be used. The message is meant for the user."""


@dataclass(frozen=True)
class Score:
    name: str
    content: list[dict]  # content blocks for the Claude API
    sends_pages: bool  # whether the pages themselves are sent, lyrics included


def load_score(paths: list[str | Path]) -> Score:
    """Read a score. Several files are taken as consecutive pages."""
    files = [Path(path) for path in paths]
    if not files:
        raise ScoreError("no file was chosen")
    content, size = [], 0
    for file in files:
        suffix = file.suffix.lower()
        if suffix in NOTATION:
            text = describe_notation(file)
            content.append({"type": "text", "text": f"<score>\n{text}\n</score>"})
        elif suffix == ".pdf":
            data = _read_pdf(file)
            size += len(data)
            content.append(_block("document", "application/pdf", data))
        elif suffix in PICTURES:
            data = _read_picture(file)
            size += len(data)
            content.append(_block("image", "image/jpeg", data))
        else:
            raise ScoreError(
                f"{file.name}: this format is not supported. In MuseScore or "
                "Guitar Pro, export the score as MusicXML and use that file."
            )
    if size > _MAX_BYTES:
        raise ScoreError(f"the score is larger than {_MAX_BYTES // 1_000_000} MB")
    sends_pages = any(file.suffix.lower() not in NOTATION for file in files)
    return Score(", ".join(file.name for file in files), content, sends_pages)


def _block(kind: str, media_type: str, data: bytes) -> dict:
    encoded = base64.standard_b64encode(data).decode("ascii")
    source = {"type": "base64", "media_type": media_type, "data": encoded}
    return {"type": kind, "source": source}


def _read_pdf(path: Path) -> bytes:
    data = path.read_bytes()
    try:
        document = pypdfium2.PdfDocument(data)
        pages = len(document)
        document.close()
    except pypdfium2.PdfiumError as error:
        raise ScoreError(f"{path.name} cannot be read as a PDF") from error
    if pages > _MAX_PDF_PAGES:
        raise ScoreError(
            f"{path.name} has {pages} pages; the limit is {_MAX_PDF_PAGES}. "
            "Use a PDF with only this song."
        )
    return data


def _read_picture(path: Path) -> bytes:
    """The picture upright, at a size Claude can use, without its metadata."""
    try:
        with Image.open(path) as original:
            picture = ImageOps.exif_transpose(original).convert("RGBA")
    except (OSError, Image.DecompressionBombError) as error:
        raise ScoreError(f"{path.name} cannot be read as a picture") from error
    picture.thumbnail((_MAX_PICTURE_SIDE, _MAX_PICTURE_SIDE))
    page = Image.new("RGB", picture.size, "white")
    page.paste(picture, mask=picture.getchannel("A"))
    output = io.BytesIO()
    page.save(output, "JPEG", quality=90)
    return output.getvalue()


def describe_notation(path: Path) -> str:
    """List each bar's harmony, in playing order. Never includes lyrics."""
    from music21 import converter, stream  # slow to import

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            score = converter.parse(path, forceSource=True)
            if not isinstance(score, stream.Score):
                raise ScoreError(f"{path.name} does not contain a single score")
            return _describe(score)
    except ScoreError:
        raise
    except Exception as error:  # music21 raises many unrelated types
        raise ScoreError(f"{path.name} cannot be read as a music score") from error


def _describe(score) -> str:
    from music21 import repeat

    rows = []
    try:
        score = score.expandRepeats()
    except repeat.ExpanderException:
        rows.append("The repeats could not be worked out: bars are in printed order.")

    # One part normally carries the chord symbols; the others may repeat them.
    parts = list(score.parts)
    symbols = [len(part.recurse().getElementsByClass("ChordSymbol")) for part in parts]
    if any(symbols):
        source = parts[symbols.index(max(symbols))]
        harmony = _chord_symbols
        rows.append("Each entry is chord@beat. A bar with no entry holds the last chord.")
    else:
        source = score.chordify()
        harmony = _notes_by_beat
        rows.append(
            "The score has no chord symbols. Each entry is the notes sounding "
            "in a beat, lowest first, as notes@beat."
        )

    bars = list(source.getElementsByClass("Measure"))
    marks = list(parts[0].getElementsByClass("Measure")) if parts else []
    if not bars:
        raise ScoreError("the score contains no bars")
    for mark in parts[0].recurse().getElementsByClass("MetronomeMark") if parts else ():
        if mark.number:
            unit = mark.referent.fullName.lower()
            rows.append(f"Tempo: {mark.number:g} per {unit}")
            break
    for signature in source.recurse().getElementsByClass("KeySignature"):
        sharps = signature.sharps
        rows.append(f"Key signature: {abs(sharps)} {'flats' if sharps < 0 else 'sharps'}")
        break
    metre = None
    for index, bar in enumerate(bars):
        for mark in marks[index].getElementsByClass("RehearsalMark") if marks[index:] else ():
            rows.append(f"[{mark.content}]")
        signature = bar.timeSignature
        if signature and signature.ratioString != metre:
            metre = signature.ratioString
            rows.append(f"Time signature: {metre}")
        label = f"bar {index + 1}"
        if bar.number != index + 1:
            label += f" (printed as {bar.number})"
        if index == 0 and bar.duration.quarterLength < bar.barDuration.quarterLength:
            label += " (pickup)"
        rows.append(f"{label}: {harmony(bar)}".rstrip())
    return "\n".join(rows)


def _chord_symbols(bar) -> str:
    entries = []
    for symbol in bar.recurse().getElementsByClass("ChordSymbol"):
        # music21 writes flats as "-".
        name = re.sub(r"(?<=[A-G])-", "b", symbol.figure or "")
        if "Cannot Be Identified" in name:
            name = symbol.root().name.replace("-", "b") + "?"
        entries.append(f"{name}@{float(symbol.beat):g}")
    return " ".join(entries)


def _notes_by_beat(bar) -> str:
    beats: dict[int, dict[str, float]] = {}
    for chord in bar.recurse().getElementsByClass("Chord"):
        notes = beats.setdefault(int(chord.beat), {})
        for pitch in chord.pitches:
            name = pitch.name.replace("-", "b")
            notes[name] = min(pitch.ps, notes.get(name, pitch.ps))
    return " ".join(
        "/".join(sorted(notes, key=notes.get)) + f"@{beat}"
        for beat, notes in sorted(beats.items())
    )
