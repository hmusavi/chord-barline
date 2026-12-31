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

from .draw import Details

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
    details: Details = Details()  # key, tempo and time signature, where known


def load_score(paths: list[str | Path]) -> Score:
    """Read a score. Several files are taken as consecutive pages."""
    files = [Path(path) for path in paths]
    if not files:
        raise ScoreError("no file was chosen")
    content, size, details = [], 0, Details()
    for file in files:
        suffix = file.suffix.lower()
        if suffix in NOTATION:
            text, found = read_notation(file)
            if details == Details():
                details = found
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
    return Score(", ".join(file.name for file in files), content, sends_pages, details)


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


def read_notation(path: Path) -> tuple[str, Details]:
    """Each bar's harmony in playing order, and the key, tempo and metre.

    Never includes lyrics.
    """
    from music21 import converter, stream  # slow to import

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            score = converter.parse(path, forceSource=True)
            if not isinstance(score, stream.Score):
                raise ScoreError(f"{path.name} does not contain a single score")
            details = _details(score)
            return _describe(score, details), details
    except ScoreError:
        raise
    except Exception as error:  # music21 raises many unrelated types
        raise ScoreError(f"{path.name} cannot be read as a music score") from error


def _details(score) -> Details:
    """What the score itself states. Anything doubtful is left empty."""
    everything = score.recurse()
    metres = [m.ratioString for m in everything.getElementsByClass("TimeSignature")]
    return Details(
        key=_key(score),
        tempo=_tempo(score),
        time_signature=", ".join(dict.fromkeys(metres)),
    )


def _key(score) -> str:
    """The stated key, if the notes bear it out.

    Files often state a major key for a minor piece, or C major for no reason.
    """
    signature = next(iter(score.recurse().getElementsByClass("KeySignature")), None)
    if signature is None:
        return ""
    likely = score.analyze("key")
    if not hasattr(signature, "mode"):  # only sharps or flats are given
        return _key_name(likely) if likely.sharps == signature.sharps else ""
    symbols = list(score.recurse().getElementsByClass("ChordSymbol"))
    last = symbols[-1] if symbols else list(score.chordify().recurse().notes)[-1]
    ends_on_tonic = last.root().name == signature.tonic.name
    if ends_on_tonic or _key_name(likely) == _key_name(signature):
        return _key_name(signature)
    return ""


def _key_name(key) -> str:
    return f"{key.tonic.name.replace('-', 'b')} {key.mode}"


def _tempo(score) -> str:
    """The printed tempo, as a range if it changes, or a word such as "Allegro"."""
    from music21.tempo import defaultTempoValues

    marks = list(score.recurse().getElementsByClass("MetronomeMark"))
    printed = [m for m in marks if m.text or (m.number and not m.numberImplicit)]
    numbered = [m for m in printed if m.number and not m.numberImplicit]
    if numbered and printed[0] is numbered[0]:
        return _tempo_range(numbered)
    if printed:
        return printed[0].text
    for text in score.recurse().getElementsByClass("TextExpression"):
        words = (text.content or "").lower().split()
        if words and words[0].strip(".,") in defaultTempoValues:
            return text.content.strip()
    # Set for playback but not printed.
    speeds = [round(m.numberSounding) for m in marks if m.numberSounding]
    return _span(speeds) if speeds else ""


def _tempo_range(marks) -> str:
    """Slowest to fastest, all counted in the first mark's beat."""
    beat = marks[0].referent
    speeds = [
        round(m.number * m.referent.quarterLength / beat.quarterLength) for m in marks
    ]
    unit = beat.fullName.lower()
    return _span(speeds) if unit == "quarter" else f"{unit} = {_span(speeds)}"


def _span(speeds: list[int]) -> str:
    low, high = min(speeds), max(speeds)
    return f"{low}" if low == high else f"{low}\u2013{high}"


def _describe(score, details: Details) -> str:
    from music21 import repeat

    rows = []
    if details.key:
        rows.append(f"Key: {details.key}")
    else:
        rows.append(
            "The key is missing or its key signature does not fit the notes. "
            f"The notes suggest {_key_name(score.analyze('key'))}."
        )
    if details.tempo:
        rows.append(f"Tempo: {details.tempo}")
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
