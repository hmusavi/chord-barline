import base64
import io

import pytest
from music21 import bar, expressions, harmony, key, meter, note, stream, tempo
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
    part = stream.Part()
    for number, chords in enumerate(bars, start=1):
        measure = stream.Measure(number=number)
        if number == 1:
            measure.append(meter.TimeSignature("4/4"))
            measure.insert(0, expressions.RehearsalMark("A"))
            for mark in marks:
                measure.insert(0, mark)
        if tempos and number in tempos:
            measure.insert(0, tempo.MetronomeMark(number=tempos[number]))
        for _ in range(4):
            sung = note.Note("C4")
            sung.lyric = "boat"
            measure.append(sung)
        for beat, chord in chords:
            measure.insert(beat - 1, harmony.ChordSymbol(chord))
        part.append(measure)
    if repeat:
        part.getElementsByClass("Measure")[-1].rightBarline = bar.Repeat("end")
    stream.Score([part]).write(kind, fp=str(path))
    return path


def test_musicxml_gives_bars_and_beats_without_lyrics(tmp_path):
    path = make_score(tmp_path / "s.musicxml", [[(1, "G"), (3, "B-m")], [], [(1, "C/E")]])
    description = describe_notation(path)
    assert "Time signature: 4/4" in description
    assert "[A]" in description
    assert "bar 1: G@1 Bbm@3\nbar 2:\nbar 3: C/E@1" in description
    assert "boat" not in description


def test_repeats_are_written_out(tmp_path):
    path = make_score(tmp_path / "s.musicxml", [[(1, "G")], [(1, "C")]], repeat=True)
    description = describe_notation(path)
    assert "bar 3 (printed as 1): G@1\nbar 4 (printed as 2): C@1" in description


def test_midi_gives_notes(tmp_path):
    path = tmp_path / "s.mid"
    part = stream.Part([meter.TimeSignature("4/4")])
    for name in ("G3", "C3"):
        part.append(note.Note(name, quarterLength=4))
    stream.Score([part]).write("midi", fp=str(path))
    description = describe_notation(path)
    assert "no chord symbols" in description
    assert "bar 1: G@1" in description and "bar 2: C@1" in description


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
        ("B-", [key.Key("B-"), tempo.MetronomeMark(number=96)], ("Bb major", "96")),
        ("F#m", [key.Key("f#"), tempo.MetronomeMark("Allegro")], ("F# minor", "Allegro")),
        ("E", [key.Key("A-")], ("", "")),  # stated key does not fit
        (
            "G",
            [tempo.MetronomeMark(number=60, referent=note.Note(quarterLength=1.5))],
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
    part = stream.Part()
    for number, (speed, length) in enumerate(marks, start=1):
        measure = stream.Measure(number=number)
        if number == 1:
            measure.append(meter.TimeSignature("4/4"))
        beat = note.Note(quarterLength=length)
        measure.insert(0, tempo.MetronomeMark(number=speed, referent=beat))
        measure.append(note.Note("C4", quarterLength=4))
        part.append(measure)
    path = tmp_path / "s.musicxml"
    stream.Score([part]).write("musicxml", fp=str(path))
    assert load_score([path]).details.tempo == expected


def test_score_fills_empty_details_but_keeps_typed_ones(chart, tmp_path):  # noqa: F811
    session, *details = app.open_chart(str(chart))[:6]
    assert details[2:] == ["", "", ""]
    details[3] = "100"  # typed tempo
    marks = [key.Key("G"), tempo.MetronomeMark(number=96)]
    first = make_score(tmp_path / "1.musicxml", [[(1, "G")]], marks=marks)
    second = make_score(tmp_path / "2.musicxml", [[(1, "D")]], marks=[key.Key("D")])

    shown = app.add_score([str(first)], session, *details)[3:8]
    assert shown == ("Paper Boat", "", "G major", "100", "4/4")
    shown = app.add_score([str(second)], session, *shown)[3:8]
    assert shown == ("Paper Boat", "", "D major", "100", "4/4")
    shown = app.remove_score(session, *shown)[3:8]
    assert shown == ("Paper Boat", "", "", "100", "")
