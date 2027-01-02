"""Turn sheet music into something Claude can read.

MusicXML is read here, and only bars, beats and harmony are passed on.
PDFs and pictures are passed on as they are, including any lyrics on the page.
"""

import base64
import io
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path
from pathlib import PurePosixPath

import pypdfium2
from PIL import Image, ImageOps

from .draw import Details

NOTATION = {".mxl", ".musicxml", ".xml"}
PICTURES = {".jpg", ".jpeg", ".png", ".webp"}
FORMATS = sorted(NOTATION | PICTURES | {".pdf"})

_MAX_PDF_PAGES = 50
_MAX_BYTES = 20_000_000  # all pages together; the API accepts 32 MB once encoded
_MAX_PICTURE_SIDE = 2500  # pixels
_STEADY = 2  # bars a tempo must last to count; slowing down briefly does not
_SAME_TEMPO = 0.05  # smaller changes are ignored


class ScoreError(ValueError):
    """The score cannot be used. The message is meant for the user."""


@dataclass(frozen=True)
class ScoreBar:
    """A bar in playing order. Beats count from 1."""

    beats: int
    chords: tuple[tuple[float, str], ...]  # (beat, chord symbol)
    # (beat, pitch class, is lowest, length), if the score has no chord symbols
    notes: tuple[tuple[float, int, bool, float], ...] = ()


@dataclass(frozen=True)
class Score:
    name: str
    content: list[dict]  # content blocks for the Claude API
    sends_pages: bool  # whether the pages themselves are sent, lyrics included
    details: Details = Details()  # key, tempo and time signature, where known
    bars: tuple[ScoreBar, ...] = ()  # empty if only Claude can read the score
    tempos: tuple[tuple[float, int], ...] = ()  # (time in bars, speed) of changes


def load_score(paths: list[str | Path]) -> Score:
    """Read a score. Several files are taken as consecutive pages."""
    files = [Path(path) for path in paths]
    if not files:
        raise ScoreError("no file was chosen")
    content, size, details, bars = [], 0, Details(), []
    tempos = []
    for file in files:
        suffix = file.suffix.lower()
        if suffix in NOTATION:
            text, found, read, changes = read_notation(file)
            tempos += [(len(bars) + time, speed) for time, speed in changes]
            bars += read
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
    return Score(
        name=", ".join(file.name for file in files),
        content=content,
        sends_pages=sends_pages,
        details=details,
        bars=() if sends_pages else tuple(bars),
        tempos=() if sends_pages else tuple(tempos),
    )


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


def read_notation(
    path: Path,
) -> tuple[str, Details, list[ScoreBar], list[tuple[float, int]]]:
    """A description for Claude, the details, the bars and the tempo changes.

    The description and bars give the harmony in playing order.

    Never includes lyrics.
    """
    try:
        root = _musicxml_root(path)
        return _describe_musicxml(path, root)
    except ScoreError:
        raise
    except (ET.ParseError, OSError, zipfile.BadZipFile) as error:
        raise ScoreError(f"{path.name} cannot be read as a music score") from error


def _musicxml_root(path: Path) -> ET.Element:
    if path.suffix.lower() == ".mxl":
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            score_name = None
            container_name = next(
                (name for name in names if name.lower() == "meta-inf/container.xml"),
                None,
            )
            if container_name:
                container = ET.fromstring(archive.read(container_name))
                rootfile = next(
                    (
                        element
                        for element in container.iter()
                        if element.tag.endswith("rootfile")
                    ),
                    None,
                )
                if rootfile is not None:
                    member = PurePosixPath(rootfile.get("full-path", ""))
                    if member.is_absolute() or ".." in member.parts:
                        raise ScoreError(f"{path.name} has an invalid score path")
                    score_name = member.as_posix()
            if score_name not in names:
                score_name = next(
                    (name for name in names if name.lower().endswith(".musicxml")),
                    next(
                        (
                            name
                            for name in names
                            if name.lower().endswith(".xml")
                            and name.lower() != "meta-inf/container.xml"
                        ),
                        None,
                    ),
                )
            if score_name is None:
                raise ScoreError(f"{path.name} does not contain a MusicXML score")
            root = ET.fromstring(archive.read(score_name))
    else:
        root = ET.parse(path).getroot()
    for element in root.iter():
        if "}" in element.tag:
            element.tag = element.tag.rsplit("}", 1)[1]
    return root


def _tag(element: ET.Element, name: str) -> str:
    return element.findtext(f".//{name}", default="", namespaces={})


def _describe_musicxml(path: Path, root: ET.Element):
    parts = root.findall(".//part")
    if not parts:
        raise ScoreError(f"{path.name} does not contain a single score")

    measures_by_part = [part.findall("./measure") for part in parts]
    if not measures_by_part[0]:
        raise ScoreError("the score contains no bars")
    expanded_indices = []
    section_start = 0
    for measure_index, measure in enumerate(measures_by_part[0]):
        expanded_indices.append(measure_index)
        for barline in measure.findall("./barline"):
            repeat = barline.find("./repeat")
            if repeat is not None and repeat.get("direction") == "backward":
                expanded_indices.extend(expanded_indices[section_start:])
    measures = [measures_by_part[0][index] for index in expanded_indices]

    rows, found, tempos = [], [], []
    tempo_unit = ""
    tempo_word = ""
    metre = beats = ""
    fifths = None
    mode = "major"
    key_name = ""
    part_divisions = [1.0] * len(parts)
    all_chords = []

    for playback_index, (source_measure_index, measure) in enumerate(
        zip(expanded_indices, measures, strict=True)
    ):
        attributes = measure.find("./attributes")
        if attributes is not None:
            divisions_text = attributes.findtext("divisions")
            if divisions_text:
                part_divisions[0] = float(divisions_text)
            time = attributes.find("time")
            if time is not None:
                beats = time.findtext("beats", "4")
                beat_type = time.findtext("beat-type", "4")
                metre = f"{beats}/{beat_type}"
                if not rows or not any(row.startswith("Time signature:") for row in rows):
                    rows.append(f"Time signature: {metre}")
            key = attributes.find("key")
            if key is not None:
                fifths_text = key.findtext("fifths")
                if fifths_text:
                    fifths = int(fifths_text)
                mode = key.findtext("mode", mode)

        if playback_index == 0:
            rehearsal = measure.find(".//rehearsal")
            if rehearsal is not None:
                rows.append(f"[{rehearsal.text or ''}]")

        chords = []
        notes = []
        tempo_directions = []
        for part_index, part_measures in enumerate(measures_by_part):
            if source_measure_index >= len(part_measures):
                continue
            part_measure = part_measures[source_measure_index]
            attributes = part_measure.find("./attributes")
            if attributes is not None:
                divisions_text = attributes.findtext("divisions")
                if divisions_text:
                    part_divisions[part_index] = float(divisions_text)
            divisions = part_divisions[part_index]
            cursor = 0.0
            last_note_onset = 0.0
            for child in part_measure:
                if child.tag.endswith("harmony"):
                    offset_text = child.get("offset")
                    beat_offset = float(offset_text) / divisions if offset_text else 0
                    root_step = child.findtext("./root/root-step", "")
                    root_alter = int(child.findtext("./root/root-alter", "0") or 0)
                    if root_step:
                        accidental = "#" * max(root_alter, 0) + "b" * max(-root_alter, 0)
                        name = root_step + accidental
                        kind = child.findtext("kind", "")
                        bass = child.findtext("./bass/bass-step", "")
                        bass_alter = int(child.findtext("./bass/bass-alter", "0") or 0)
                        if kind and "minor" in kind:
                            name += "m"
                        elif kind and kind not in ("major", "none"):
                            suffix = {
                                "major-seventh": "maj7",
                                "minor-seventh": "m7",
                                "dominant": "7",
                                "diminished": "dim",
                                "half-diminished": "m7b5",
                            }.get(kind, kind)
                            name += suffix
                        if bass:
                            name += "/" + bass + ("b" * max(-bass_alter, 0))
                        chords.append((beat_offset + 1, name))
                elif child.tag.endswith("backup"):
                    duration = float(child.findtext("duration", "0")) / divisions
                    cursor = max(0, cursor - duration)
                elif child.tag.endswith("forward"):
                    cursor += float(child.findtext("duration", "0")) / divisions
                elif child.tag.endswith("note"):
                    pitch = child.find("pitch")
                    is_chord_note = child.find("chord") is not None
                    onset = last_note_onset if is_chord_note else cursor
                    if pitch is not None:
                        step = pitch.findtext("step", "")
                        alter = int(pitch.findtext("alter", "0") or 0)
                        octave = int(pitch.findtext("octave", "4") or 4)
                        pitch_class = (
                            {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}[step]
                            + alter
                        ) % 12
                        pitch_value = 12 * (octave + 1) + pitch_class
                        length = float(child.findtext("duration", "0")) / divisions
                        notes.append((onset + 1, pitch_class, pitch_value, length))
                    if not is_chord_note:
                        last_note_onset = cursor
                        cursor += float(child.findtext("duration", "0")) / divisions
            tempo_directions.extend(part_measure.findall("./direction"))

        for direction in tempo_directions:
            for metronome in direction.findall("./direction-type/metronome"):
                unit = metronome.findtext("beat-unit", "quarter")
                per_minute = metronome.findtext("per-minute")
                if metronome.get("text"):
                    tempo_word = metronome.get("text")
                if per_minute:
                    if metronome.find("beat-unit-dot") is not None:
                        tempo_unit = f"dotted {unit}"
                        speed = round(float(per_minute))
                    else:
                        beat_length = {"whole": 4, "half": 2, "quarter": 1,
                                       "eighth": 0.5, "16th": 0.25}.get(unit, 1)
                        speed = round(float(per_minute) * beat_length)
                        if tempo_unit:
                            speed = round(float(per_minute) * 2 / 3)
                    tempos.append((float(playback_index), speed))
            sound = direction.find("sound")
            if sound is not None and sound.get("tempo"):
                tempos.append((float(playback_index), round(float(sound.get("tempo")))))

        chords = sorted(set(chords), key=lambda chord: chord[0])
        text = " ".join(f"{name}@{beat:g}" for beat, name in chords)
        label = f"bar {playback_index + 1}"
        printed = measure.get("number")
        if printed and printed != str(playback_index + 1):
            label += f" (printed as {printed})"
        if playback_index == 0:
            implicit = measure.get("implicit") == "yes"
            if implicit:
                label += " (pickup)"
        rows.append(f"{label}: {text}".rstrip())
        lowest_by_beat = {}
        for beat, _, pitch_value, _ in notes:
            lowest_by_beat[beat] = min(
                pitch_value, lowest_by_beat.get(beat, pitch_value)
            )
        notes = tuple(
            (beat, pitch, pitch_value == lowest_by_beat[beat], length)
            for beat, pitch, pitch_value, length in notes
        )
        found.append(ScoreBar(int(beats or "4"), tuple(chords), notes))
        all_chords.extend(chords)

    if not found:
        raise ScoreError("the score contains no bars")

    key_signature = ""
    if fifths is not None:
        key_signature = f"{abs(fifths)} {'flats' if fifths < 0 else 'sharps'}"
        rows.insert(0, f"Key signature: {key_signature}")
        tonic = _tonic_for_fifths(fifths)
        key_name = f"{tonic} {mode}"
        if all_chords:
            root_name = re.sub(r"[^A-Gb#]", "", all_chords[-1][1])
            if mode == "minor" and root_name in ("", tonic):
                pass
            elif mode == "major" and root_name == tonic:
                pass
            elif root_name not in (tonic, _relative_tonic(tonic, mode)):
                key_name = ""

    speeds = _merge(tempos, _SAME_TEMPO)
    ends = [time for time, _ in speeds[1:]] + [len(measures)]
    tempos = [(time, speed) for (time, speed), end in zip(speeds, ends) if end - time >= _STEADY]
    tempos = _merge(tempos, _SAME_TEMPO)
    detail_tempos = tempos if len(measures) > 3 else _merge(
        [(time, speed) for time, speed in _merge(
            [(time, speed) for time, speed in speeds],
            _SAME_TEMPO,
        )],
        _SAME_TEMPO,
    )
    tempo_text = tempo_word or _tempo_text(detail_tempos, tempo_unit)
    details = Details(key=key_name, tempo=tempo_text, time_signature=metre)
    if key_name:
        rows.insert(0, f"Key: {key_name}")
    if tempo_text:
        rows.insert(0 if not key_name else 1, f"Tempo: {tempo_text}")
    rows.insert(0, "The score has chord symbols." if all_chords else
                "The score has no chord symbols.")
    if all_chords:
        rows.insert(1, "Each entry is chord@beat. A bar with no entry holds the last chord.")
    return "\n".join(rows), details, found, tempos


def _tonic_for_fifths(fifths: int) -> str:
    major = ["Cb", "Gb", "Db", "Ab", "Eb", "Bb", "F", "C", "G", "D", "A", "E", "B", "F#", "C#"]
    index = fifths + 7
    return major[index] if 0 <= index < len(major) else "C"


def _relative_tonic(tonic: str, mode: str) -> str:
    names = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
    if mode != "minor":
        return tonic
    if tonic not in names:
        return tonic
    index = names.index(tonic)
    return names[(index - 3) % 12]


def _tempo_text(tempos: list[tuple[float, int]], unit: str = "") -> str:
    if not tempos:
        return ""
    speeds = _merge(tempos, _SAME_TEMPO)
    low, high = min(speed for _, speed in speeds), max(speed for _, speed in speeds)
    span = str(low) if low == high else f"{low}\u2013{high}"
    return f"{unit} = {span}" if unit else span

def _merge(speeds: list[tuple[float, int]], tolerance: float) -> list[tuple[float, int]]:
    merged = []
    for time, speed in speeds:
        if not merged or abs(speed - merged[-1][1]) > tolerance * merged[-1][1]:
            merged.append((time, speed))
    return merged
