import gradio as gr
import pytest
import xml.etree.ElementTree as ET
from test_chat import fake_client, text
from test_extract import make_pdf
from test_score import make_score

from chord_barlines import app
from chord_barlines.draw import TempoMark
from chord_barlines.extract import extract_chords
from chord_barlines.match import MatchError, _parse, match_bars
from chord_barlines.score import ScoreBar, load_score


def bars(*chords):
    """4/4 bars, each a string such as "G D@3"."""
    return tuple(
        ScoreBar(4, tuple((float(b or 1), n) for n, _, b in (c.partition("@") for c in bar.split())))
        for bar in chords
    )


@pytest.fixture
def match(tmp_path):
    def run(lines, *score, tempos=()):
        words = [(50, 100 + 30 * i, line) for i, line in enumerate(lines)]
        chart = extract_chords(make_pdf(tmp_path / "c.pdf", words))
        return match_bars(chart, bars(*score), tempos)

    return run


def starts(result):
    return [bar.chord for bar in result.bars if bar.offset is None]


def test_two_chords_share_a_bar(match):
    result = match(["G    D    Em    C"], "G D@3", "Em", "C")
    assert starts(result) == [1, 3, 4]
    assert result.unmatched == [] and result.jumps == []


def test_held_chord_gets_a_line_and_the_song_a_closing_one(match):
    result = match(["G          D    C"], "G", "", "D", "C")
    assert starts(result) == [1, 2, 3]
    assert [bar.chord for bar in result.bars if bar.offset] == [1, 3]


def test_printed_bar_lines_are_not_doubled(match):
    result = match(["| G | D    Em |", "C    D"], "G", "D", "Em", "C", "D")
    assert starts(result) == [3, 4, 5]


def test_other_key_and_simplified_chords(match):
    result = match(["G    D    Em    C"], "A E/G#@3", "F#m7", "Dmaj7")
    assert starts(result) == [1, 3, 4]
    assert result.transposed == 2


def test_chart_may_repeat_what_the_score_has_once(match):
    lines = ["G    C    D    G", "Em    A    D", "G    C    D    G"]
    result = match(lines, "G C@3", "D G@3", "Em", "A", "D")
    assert starts(result) == [1, 3, 5, 6, 7, 8, 10]
    assert result.jumps == [8]


def test_chord_missing_from_the_score_is_reported(match):
    result = match(["G    C    F#    D    G"], "G", "C", "D", "G")
    assert result.unmatched == [3]
    assert starts(result) == [1, 2, 4, 5]


def test_another_song_is_refused(match):
    with pytest.raises(MatchError, match="another song"):
        match(["G    Bb    F#m    C#"], "D", "D", "D")


@pytest.mark.parametrize(
    "one, other",
    [("Bm7", "D/B"), ("F#m7", "A/F#"), ("Cmaj7", "CM7"), ("Dm7b5", "Fm/D")],
)
def test_the_same_notes_under_two_names(one, other):
    assert _parse(one)[0] == _parse(other)[0]


def test_unaccompanied_melody_is_explained(tmp_path):
    path = tmp_path / "m.musicxml"
    score = ET.Element("score-partwise")
    part = ET.SubElement(score, "part")
    measure = ET.SubElement(part, "measure", {"number": "1"})
    attributes = ET.SubElement(measure, "attributes")
    time = ET.SubElement(attributes, "time")
    ET.SubElement(time, "beats").text = "4"
    ET.SubElement(time, "beat-type").text = "4"
    for step in ("G", "B", "D", "C"):
        note = ET.SubElement(measure, "note")
        pitch = ET.SubElement(note, "pitch")
        ET.SubElement(pitch, "step").text = step
        ET.SubElement(pitch, "octave").text = "4"
        ET.SubElement(note, "duration").text = "1"
    ET.ElementTree(score).write(path, encoding="utf-8", xml_declaration=True)
    pdf = make_pdf(tmp_path / "c.pdf", [(50, 100, "G    C")])
    chart = extract_chords(pdf)
    with pytest.raises(MatchError, match="one note at a time"):
        match_bars(chart, load_score([path]).bars)

    session, *details = app.open_chart(str(pdf))[:6]
    session._client, requests = fake_client(text("Claude should not be called"))
    session.use_score(load_score([path]))
    before = session.bar_list()
    output = list(app.add_bars([], session, *details))[-1]

    assert session.bar_list() == before
    assert len(requests) == 0
    assert "only one note at a time" in output[1][-1]["content"]
    assert "No bar lines were changed" in output[1][-1]["content"]


def test_multipart_score_uses_accompaniment_for_chord_inference(tmp_path):
    score = ET.Element("score-partwise")
    vocal = ET.SubElement(score, "part", {"id": "P1"})
    piano = ET.SubElement(score, "part", {"id": "P2"})

    for measure_number, root, third, fifth in (
        ("1", "C", "E", "G"),
        ("2", "G", "B", "D"),
    ):
        for part in (vocal, piano):
            measure = ET.SubElement(part, "measure", {"number": measure_number})
            if measure_number == "1":
                attributes = ET.SubElement(measure, "attributes")
                ET.SubElement(attributes, "divisions").text = "4"
                time = ET.SubElement(attributes, "time")
                ET.SubElement(time, "beats").text = "4"
                ET.SubElement(time, "beat-type").text = "4"

            steps = ("C",) if part is vocal else (root, third, fifth)
            for index, step in enumerate(steps):
                note = ET.SubElement(measure, "note")
                if index:
                    ET.SubElement(note, "chord")
                pitch = ET.SubElement(note, "pitch")
                ET.SubElement(pitch, "step").text = step
                ET.SubElement(pitch, "octave").text = "4"
                ET.SubElement(note, "duration").text = "4"

    path = tmp_path / "multipart.musicxml"
    ET.ElementTree(score).write(path, encoding="utf-8", xml_declaration=True)
    score_bars = load_score([path]).bars
    assert all(
        len({pitch for beat, pitch, _, _ in bar.notes if beat == 1}) > 1
        for bar in score_bars
    )

    chart = extract_chords(
        make_pdf(tmp_path / "chart.pdf", [(50, 100, "C    G")])
    )
    result = match_bars(chart, score_bars)

    assert result.unmatched == []


def test_app_uses_the_score_and_not_claude(tmp_path):
    chart = make_pdf(tmp_path / "Boat.pdf", [(50, 100, "G    D    Em    C")])
    session, *details = app.open_chart(str(chart))[:6]
    session._client, requests = fake_client(text("From Claude"))
    list(app.add_bars([], session, *details))
    assert len(requests) == 1  # no score: Claude is asked

    session.set_bar_list("2")
    path = make_score(tmp_path / "s.musicxml", [[(1, "G"), (3, "D")], [(1, "Em")], [(1, "C")]])
    outputs = app.add_score([str(path)], session, *details)
    assert outputs[-1]["value"] == "Add bar lines from the score"
    history = list(app.add_bars([], session, *details))[-1][1]
    assert session.bar_list().startswith("1 3 4")
    assert "```\n2\n```" in history[-1]["content"]

    pages = make_pdf(tmp_path / "s.pdf", [(9, 99, "x")])
    app.add_score([str(pages)], session, *details)
    with pytest.raises(gr.Error, match="Only Claude can read"):
        list(app.add_bars([], session, *details))
    assert len(requests) == 1


def test_bar_lines_button_requires_an_open_chart():
    assert app._bars_button(None)["interactive"] is False


def test_bar_lines_button_is_enabled_for_open_chart(tmp_path):
    chart = make_pdf(tmp_path / "chart.pdf", [(50, 100, "G    C")])
    session, *_ = app.open_chart(str(chart))

    assert app._bars_button(session)["interactive"] is True


def test_tempo_changes_are_marked_where_they_start(match):
    score = ["G", "D", "Em", "C"]
    lines = ["G    D", "Em    C"]
    assert match(lines, *score, tempos=((0, 80),)).tempos == []
    result = match(lines, *score, tempos=((0, 80), (2, 120)))
    assert result.tempos == [TempoMark(1, 80), TempoMark(3, 120)]


@pytest.mark.parametrize(
    "marks, expected, shown",
    [
        ({1: 80, 5: 120}, ((0, 80), (4, 120)), "80\u2013120"),
        ({1: 80, 4: 50, 5: 80}, ((0, 80),), "80"),  # slows down for one bar
        ({1: 80, 5: 82}, ((0, 80),), "80"),
    ],
)
def test_only_lasting_tempos_count(tmp_path, marks, expected, shown):
    path = make_score(tmp_path / "s.musicxml", [[(1, "G")]] * 8, tempos=marks)
    score = load_score([path])
    assert score.tempos == expected
    assert score.details.tempo == shown
