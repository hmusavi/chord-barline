import pdfplumber
import pytest
from test_extract import make_pdf

from chord_barlines.chat import Session
from chord_barlines.cli import main
from chord_barlines.extract import extract_chords
from chord_barlines.reflow import keep_together

TOP = [(50, 100, "G    D"), (50, 113, "A paper boat goes by")]


def reflow(tmp_path, *pages):
    path = make_pdf(tmp_path / "chart.pdf", *pages)
    chart = extract_chords(path)
    return chart, keep_together(path, tmp_path / "moved.pdf", chart)


def places(chart):
    return [(chord.name, chord.page) for chord in chart.chords]


def words(path, page):
    with pdfplumber.open(path) as pdf:
        return [w["text"] for w in pdf.pages[page - 1].extract_words()]


def test_chords_move_to_the_page_of_their_lyric(tmp_path):
    first = [*TOP, (80, 760, "Em   C")]
    second = [(50, 60, "And down the stream"), (50, 80, "D"), (50, 93, "it sails")]
    _, chart = reflow(tmp_path, first, second)
    assert places(chart) == [("G", 1), ("D", 1), ("Em", 2), ("C", 2), ("D", 2)]
    assert chart.chords[2].x0 == pytest.approx(80)
    lyric = next(box for box in chart.occupied if box[0] == 2 and box[2] > chart.chords[2].top)
    assert lyric[2] - chart.chords[2].top == pytest.approx(13, abs=0.1)
    # Really moved: not left behind on the first page.
    assert words(tmp_path / "moved.pdf", 1) == "G D A paper boat goes by".split()


def test_heading_moves_too_and_the_page_grows_if_needed(tmp_path):
    first = [*TOP, (50, 745, "[Chorus]"), (80, 758, "Em   C")]
    _, chart = reflow(tmp_path, first, [(50, 30, "And down the stream")])
    assert places(chart)[2:] == [("Em", 2), ("C", 2)]
    assert words(tmp_path / "moved.pdf", 2)[:3] == ["[Chorus]", "Em", "C"]
    assert chart.page_sizes[1][1] > chart.page_sizes[0][1]
    assert min(box[2] for box in chart.occupied if box[0] == 2) == pytest.approx(18, abs=0.1)


@pytest.mark.parametrize(
    "last, following",
    [
        ([(50, 747, "Em   C"), (50, 760, "with its lyric")], [(50, 60, "More words")]),
        ([(50, 760, "Em   C")], [(50, 60, "D    G"), (50, 73, "More words")]),
        ([(50, 760, "Em   C")], [(50, 60, "[Verse 2]"), (50, 73, "More words")]),
        ([(50, 760, "| Em | C |")], [(50, 60, "More words")]),
        ([(50, 700, "Em   C")], [(50, 780, "Not for sale")]),
    ],
)
def test_other_page_breaks_are_left_alone(tmp_path, last, following):
    before, after = reflow(tmp_path, [*TOP, *last], following)
    assert after is before
    assert not (tmp_path / "moved.pdf").exists()


def test_footer_and_page_number_stay_in_place(tmp_path):
    first = [(300, 20, "1"), *TOP, (50, 700, "Em   C"), (50, 780, "Not for sale")]
    second = [(300, 20, "2"), (50, 80, "And down the stream"), (50, 780, "Not for sale")]
    _, chart = reflow(tmp_path, first, second)
    assert places(chart)[2:] == [("Em", 2), ("C", 2)]
    assert words(tmp_path / "moved.pdf", 1)[-3:] == ["Not", "for", "sale"]
    assert words(tmp_path / "moved.pdf", 2)[:4] == ["2", "Em", "C", "And"]


def test_bar_lines_follow_the_moved_chords(tmp_path):
    path = make_pdf(tmp_path / "c.pdf", [*TOP, (80, 760, "Em   C")], [(50, 60, "And down")])
    original = path.read_bytes()
    session = Session(path)
    session.set_bar_list("1 3")
    (tmp_path / "bars.txt").write_text("1 3")
    assert main(["draw", str(path), str(tmp_path / "bars.txt")]) == 0
    for output in (session.output_pdf, tmp_path / "c-bars.pdf"):
        with pdfplumber.open(output) as pdf:
            assert [len(page.lines) for page in pdf.pages] == [1, 1]
    assert main(["draw", str(path), str(tmp_path / "bars.txt"), "-o", str(path)]) == 1
    assert path.read_bytes() == original
