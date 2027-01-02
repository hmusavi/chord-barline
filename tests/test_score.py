import base64
import io
from types import SimpleNamespace
import zipfile
import xml.etree.ElementTree as ET

import pytest
from PIL import Image
from test_chat import chart, fake_client, text  # noqa: F401
from test_extract import make_pdf

from chord_barlines import app
from chord_barlines.chat import ChatError, Session
from chord_barlines.score import FORMATS, ScoreError, load_score, read_notation


def describe_notation(path):
    return read_notation(path)[0]


def make_score(path, bars, repeat=False, kind="musicxml", marks=(), tempos=None):
    """Write a 4/4 score. Each bar is a list of (beat, chord)."""
    score = ET.Element("score-partwise")
    part = ET.SubElement(score, "part")
    for number, chords in enumerate(bars, start=1):
        measure = ET.SubElement(part, "measure", {"number": str(number)})
        if number == 1:
            attributes = ET.SubElement(measure, "attributes")
            ET.SubElement(attributes, "divisions").text = "1"
            time = ET.SubElement(attributes, "time")
            ET.SubElement(time, "beats").text = "4"
            ET.SubElement(time, "beat-type").text = "4"
            rehearsal = ET.SubElement(measure, "direction")
            direction_type = ET.SubElement(rehearsal, "direction-type")
            ET.SubElement(direction_type, "rehearsal").text = "A"
            for mark in marks:
                if hasattr(mark, "tonic"):
                    key = ET.SubElement(attributes, "key")
                    tonic = getattr(mark.tonic, "name", "")
                    tonic = tonic.replace("-", "b") if tonic else ""
                    fifths = getattr(mark, "sharps", 0)
                    ET.SubElement(key, "fifths").text = str(fifths)
                    ET.SubElement(key, "mode").text = getattr(mark, "mode", "major")
                elif hasattr(mark, "number") or hasattr(mark, "text"):
                    direction = ET.SubElement(measure, "direction")
                    direction_type = ET.SubElement(direction, "direction-type")
                    metronome = ET.SubElement(direction_type, "metronome")
                    if getattr(mark, "text", None):
                        ET.SubElement(metronome, "beat-unit").text = "quarter"
                        metronome.set("text", mark.text)
                    if getattr(mark, "number", None):
                        ET.SubElement(metronome, "beat-unit").text = "quarter"
                        if getattr(mark, "dotted", False):
                            ET.SubElement(metronome, "beat-unit-dot")
                        ET.SubElement(metronome, "per-minute").text = str(mark.number)
        if tempos and number in tempos:
            direction = ET.SubElement(measure, "direction")
            direction_type = ET.SubElement(direction, "direction-type")
            metronome = ET.SubElement(direction_type, "metronome")
            ET.SubElement(metronome, "beat-unit").text = "quarter"
            ET.SubElement(metronome, "per-minute").text = str(tempos[number])
        for beat, chord in chords:
            harmony = ET.SubElement(measure, "harmony", {"offset": str(beat - 1)})
            root = ET.SubElement(harmony, "root")
            step = chord[0]
            ET.SubElement(root, "root-step").text = step
            if len(chord) > 1 and chord[1] in ("#", "b"):
                ET.SubElement(root, "root-alter").text = "1" if chord[1] == "#" else "-1"
            if len(chord) > 1 and chord[1] == "-":
                ET.SubElement(root, "root-alter").text = "-1"
            suffix = chord.replace(step, "", 1).replace("#", "").replace("b", "", 1)
            if "/" in suffix:
                chord_name, bass = suffix.split("/", 1)
                suffix = chord_name
            else:
                bass = ""
            kind = "minor" if suffix.startswith(("m", "-")) else "major"
            ET.SubElement(harmony, "kind").text = kind
            if bass:
                bass_tag = ET.SubElement(harmony, "bass")
                ET.SubElement(bass_tag, "bass-step").text = bass[0]
        for beat in range(1, 5):
            note = ET.SubElement(measure, "note")
            pitch = ET.SubElement(note, "pitch")
            ET.SubElement(pitch, "step").text = "C"
            ET.SubElement(pitch, "octave").text = "4"
            ET.SubElement(note, "duration").text = "1"
    if repeat:
        barline = ET.SubElement(measure, "barline", {"location": "right"})
        repeat = ET.SubElement(barline, "repeat", {"direction": "backward"})
    ET.ElementTree(score).write(path, encoding="utf-8", xml_declaration=True)
    return path


def key_mark(tonic, fifths, mode="major"):
    return SimpleNamespace(tonic=SimpleNamespace(name=tonic), sharps=fifths, mode=mode)


def tempo_mark(number=None, text=None, dotted=False):
    mark = SimpleNamespace(number=number, text=text)
    if dotted:
        mark.dotted = True
    return mark


def test_musicxml_gives_bars_and_beats_without_lyrics(tmp_path):
    path = make_score(tmp_path / "s.musicxml", [[(1, "G"), (3, "B-m")], [], [(1, "C/E")]])
    description = describe_notation(path)
    assert "Time signature: 4/4" in description
    assert "[A]" in description
    assert "bar 1: G@1 Bbm@3\nbar 2:\nbar 3: C/E@1" in description
    assert "boat" not in description


def test_mxl_uses_container_rootfile(tmp_path):
    path = tmp_path / "score.mxl"
    container = (
        '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="score.xml"/></rootfiles></container>'
    )
    score = (
        '<score-partwise xmlns="http://www.musicxml.org/ns/musicxml">'
        "<part><measure number=\"1\"><attributes><time><beats>4</beats>"
        "</time></attributes><harmony><root><root-step>G</root-step></root>"
        "<kind>major</kind></harmony></measure></part></score-partwise>"
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("META-INF/container.xml", container)
        archive.writestr("score.xml", score)

    assert "bar 1: G@1" in describe_notation(path)


def test_repeats_are_written_out(tmp_path):
    path = make_score(tmp_path / "s.musicxml", [[(1, "G")], [(1, "C")]], repeat=True)
    description = describe_notation(path)
    assert "bar 3 (printed as 1): G@1\nbar 4 (printed as 2): C@1" in description


def test_pictures_become_small_upright_jpegs_without_metadata(tmp_path):
    path = tmp_path / "page.jpg"
    exif = Image.Exif()
    exif[0x0112] = 6  # turned on its side
    exif[0x010F] = "MyPhone"
    Image.new("RGB", (4000, 3000), "white").save(path, exif=exif)
    score = load_score([path, path])
    assert score.sends_pages and len(score.content) == 2
    source = score.content[0]["source"]
    image = Image.open(io.BytesIO(base64.b64decode(source["data"])))
    assert image.size == (1875, 2500)
    assert not image.getexif()


@pytest.mark.parametrize("suffix", [".mid", ".midi"])
def test_midi_files_are_not_supported(tmp_path, suffix):
    path = tmp_path / f"score{suffix}"
    path.write_bytes(b"MThd")
    with pytest.raises(ScoreError, match="not supported"):
        load_score([path])


@pytest.mark.parametrize("suffix", [*FORMATS, ".mscz", ".gp"])
def test_unusable_files_are_explained(tmp_path, suffix):
    path = tmp_path / f"bad{suffix}"
    path.write_bytes(b"nonsense")
    with pytest.raises(ScoreError):
        load_score([path])


def test_score_is_sent_once_and_again_after_a_failure(chart, tmp_path):  # noqa: F811
    client, requests = fake_client(500, text("a"), text("b"), text("c"), text("d"))
    session = Session(chart, client)
    session.score = load_score([make_pdf(tmp_path / "s.pdf", [(9, 99, "x")])])
    with pytest.raises(ChatError):
        list(session.send("one"))
    list(session.send("one"))
    list(session.send("two"))
    session.use_score(None)
    list(session.send("three"))
    session.restart_conversation()
    list(session.send("four"))

    document, message = requests[1]["messages"][-1]["content"]
    assert document["type"] == "document"
    assert "s.pdf" in message["text"] and "<chart>" in message["text"]
    assert requests[2]["messages"][-1]["content"] == "two"
    assert "removed the sheet music" in requests[3]["messages"][-1]["content"]
    assert "sheet music" not in requests[4]["messages"][-1]["content"]


def test_app_warns_when_pages_are_sent(chart, tmp_path):  # noqa: F811
    session, *details = app.open_chart(str(chart))[:6]
    pdf = make_pdf(tmp_path / "s.pdf", [(9, 99, "x")])
    assert "including any lyrics" in app.add_score([str(pdf)], session, *details)[2]
    assert session.details.key == ""
    xml = make_score(tmp_path / "s.musicxml", [[(1, "G")]])
    assert "without Claude" in app.add_score([str(xml)], session, *details)[2]
    assert session.score.name == "s.musicxml"
    app.remove_score(session, *details)
    assert session.score is None


@pytest.mark.parametrize(
    "chord, marks, expected",
    [
        ("B-", [key_mark("Bb", -2), tempo_mark(96)], ("Bb major", "96")),
        ("F#m", [key_mark("F#", 6, "minor"), tempo_mark(text="Allegro")], ("F# minor", "Allegro")),
        ("E", [key_mark("Ab", -4)], ("", "")),  # stated key does not fit
        (
            "G",
            [tempo_mark(60, dotted=True)],
            ("", "dotted quarter = 60"),
        ),
        ("G", [], ("", "")),
    ],
)
def test_key_tempo_and_metre_are_read(tmp_path, chord, marks, expected):
    path = make_score(tmp_path / "s.musicxml", [[(1, chord)]], marks=marks)
    details = load_score([path]).details
    assert (details.key, details.tempo) == expected
    assert details.time_signature == "4/4"


@pytest.mark.parametrize(
    "marks, expected",
    [
        ([(120, 1), (96, 1), (108, 1)], "96\u2013120"),
        ([(96, 1), (96, 1)], "96"),
        ([(60, 1.5), (120, 1)], "dotted quarter = 60\u201380"),
    ],
)
def test_changing_tempo_gives_a_range(tmp_path, marks, expected):
    score = ET.Element("score-partwise")
    part = ET.SubElement(score, "part")
    for number, (speed, length) in enumerate(marks, start=1):
        measure = ET.SubElement(part, "measure", {"number": str(number)})
        if number == 1:
            attributes = ET.SubElement(measure, "attributes")
            time = ET.SubElement(attributes, "time")
            ET.SubElement(time, "beats").text = "4"
            ET.SubElement(time, "beat-type").text = "4"
        direction = ET.SubElement(measure, "direction")
        direction_type = ET.SubElement(direction, "direction-type")
        metronome = ET.SubElement(direction_type, "metronome")
        if length == 1.5:
            ET.SubElement(metronome, "beat-unit").text = "quarter"
            ET.SubElement(metronome, "beat-unit-dot")
        elif length == 0.5:
            ET.SubElement(metronome, "beat-unit").text = "eighth"
        else:
            ET.SubElement(metronome, "beat-unit").text = "quarter"
        ET.SubElement(metronome, "per-minute").text = str(speed)
    path = tmp_path / "s.musicxml"
    ET.ElementTree(score).write(path, encoding="utf-8", xml_declaration=True)
    assert load_score([path]).details.tempo == expected


def test_score_fills_empty_details_but_keeps_typed_ones(chart, tmp_path):  # noqa: F811
    session, *details = app.open_chart(str(chart))[:6]
    assert details[2:] == ["", "", ""]
    details[3] = "100"  # typed tempo
    marks = [key_mark("G", 1), tempo_mark(96)]
    first = make_score(tmp_path / "1.musicxml", [[(1, "G")]], marks=marks)
    second = make_score(tmp_path / "2.musicxml", [[(1, "D")]], marks=[key_mark("D", 2)])

    shown = app.add_score([str(first)], session, *details)[3:8]
    assert shown == ("Paper Boat", "", "G major", "100", "4/4")
    shown = app.add_score([str(second)], session, *shown)[3:8]
    assert shown == ("Paper Boat", "", "D major", "100", "4/4")
    shown = app.remove_score(session, *shown)[3:8]
    assert shown == ("Paper Boat", "", "", "100", "")
