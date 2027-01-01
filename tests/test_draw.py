import pdfplumber
import pytest
from pypdf import PdfWriter
from pypdf.generic import RectangleObject
from test_extract import make_pdf

from chord_barlines.cli import main
from chord_barlines.draw import Bar, BarListError, Details, parse_bar_list
from chord_barlines.extract import extract_chords


@pytest.fixture
def chart(tmp_path):
    return make_pdf(
        tmp_path / "chart.pdf",
        [(50, 100, "G    D Em"), (50, 114, "A paper boat goes by")],
        [(80, 100, "Em")],
    )


def run(chart, text, *extra):
    bars = chart.with_name("bars.txt")
    bars.write_text(text, encoding="utf-8")
    return main(["draw", str(chart), str(bars), *map(str, extra)])


def drawn(path):
    with pdfplumber.open(path) as pdf:
        return [
            (page.page_number, line["x0"], line["top"], line["bottom"])
            for page in pdf.pages
            for line in page.lines
        ]


def test_parse():
    assert parse_bar_list("# verse\n1, 3 # x\n\n4+60.5") == [
        Bar(1, None, 2),
        Bar(3, None, 2),
        Bar(4, 60.5, 4),
    ]


@pytest.mark.parametrize("text", ["", "# only", "x", "-1", "3-4", "2+", "1.5"])
def test_parse_errors(text):
    with pytest.raises(BarListError):
        parse_bar_list(text)


def test_draws_on_a_copy(chart):
    original = chart.read_bytes()
    assert run(chart, "1 2 2+4 4") == 0

    assert chart.read_bytes() == original
    output = chart.with_name("chart-bars.pdf")
    before, after = extract_chords(chart), extract_chords(output)
    assert after.chords == before.chords
    footers = [box for box in after.occupied if box not in before.occupied]
    assert all(top > 770 for _, _, top, _, _ in footers)
    g, d, _, em = before.chords
    expected = [
        (1, 47, g.top, g.bottom),
        (1, 77, d.top, d.bottom),
        (1, 84, d.top, d.bottom),
        (2, 77, em.top, em.bottom),
    ]
    assert len(drawn(output)) == 4
    for actual, wanted in zip(drawn(output), expected):
        assert actual == pytest.approx(wanted, abs=0.02)


def test_tight_chords_share_the_gap(tmp_path):
    # G ends at 56, so the gap is 4 points: too narrow for the usual 3.
    chart = make_pdf(tmp_path / "chart.pdf", [(50, 100, "G"), (60, 100, "D")])
    assert run(chart, "2") == 0
    [(_, x, _, _)] = drawn(tmp_path / "chart-bars.pdf")
    assert x == pytest.approx(58)


def test_page_box_not_at_origin(chart):
    writer = PdfWriter(clone_from=chart)
    writer.pages[0].mediabox = RectangleObject((20, 30, 600, 800))
    writer.write(chart)
    assert run(chart, "1") == 0
    [(_, x, top, bottom)] = drawn(chart.with_name("chart-bars.pdf"))
    g = extract_chords(chart).chords[0]
    assert (x, top, bottom) == pytest.approx((g.x0 - 3, g.top, g.bottom), abs=0.02)


@pytest.mark.parametrize("text", ["0", "5", "1+900", "nope"])
def test_bad_list_writes_nothing(chart, capsys, text):
    assert run(chart, text) == 1
    assert "error:" in capsys.readouterr().err
    assert not chart.with_name("chart-bars.pdf").exists()


def test_rotated_page_is_refused(chart, capsys):
    writer = PdfWriter(clone_from=chart)
    writer.pages[1].rotate(180)
    writer.write(chart)
    assert run(chart, "4") == 1
    assert "error:" in capsys.readouterr().err


def test_never_overwrites_the_chart(chart):
    original = chart.read_bytes()
    assert run(chart, "1", "-o", chart) == 1
    assert chart.read_bytes() == original


def test_list_must_be_text(chart, capsys):
    bars = chart.with_name("bars.txt")
    bars.write_bytes("1 2".encode("utf-16"))
    assert main(["draw", str(chart), str(bars)]) == 1
    assert "UTF-8" in capsys.readouterr().err


def test_number_writes_a_numbered_copy(chart, capsys):
    original = chart.read_bytes()
    assert main(["number", str(chart)]) == 0
    assert chart.read_bytes() == original

    with pdfplumber.open(chart.with_name("chart-numbered.pdf")) as pdf:
        numbers = [
            (page.page_number, char["text"], char["x0"], char["top"])
            for page in pdf.pages
            for char in page.chars
            if char["fontname"] == "Helvetica" and char["top"] < 770
        ]
        assert "paper boat" in pdf.pages[0].extract_text()
    chords = extract_chords(chart).chords
    assert [(n[0], n[1]) for n in numbers] == [(1, "1"), (1, "2"), (1, "3"), (2, "4")]
    for (_, _, x, top), chord in zip(numbers, chords, strict=True):
        assert x == pytest.approx(chord.x1 + 0.5, abs=0.02)
        assert abs(top - chord.top) < 4


def test_number_never_overwrites_the_chart(chart):
    original = chart.read_bytes()
    assert main(["number", str(chart), "-o", str(chart)]) == 1
    assert chart.read_bytes() == original


def details_page(chart, *options):
    assert run(chart, "1", *options) == 0
    with pdfplumber.open(chart.with_name("chart-bars.pdf")) as pdf:
        page = pdf.pages[0]
        return float(page.height), page.extract_text_lines(), page.lines[0]


def test_details_are_printed_in_the_top_margin(chart):
    options = "--song Bølge --artist Me --key Gm --tempo 96 --time 3/4".split()
    height, lines, _ = details_page(chart, *options)
    assert height == 800
    assert lines[0]["text"] == "Bølge \u2013 Me"
    assert lines[1]["text"].split(" \u2022 ") == ["Key: Gm", "Tempo: = 96", "Time: 3/4"]
    assert lines[2]["text"].startswith("G")
    assert lines[1]["bottom"] < lines[2]["top"]


@pytest.mark.parametrize(
    "tempo, printed",
    [
        ("96", "\u2669 = 96"),
        ("96 BPM", "\u2669 = 96"),
        ("96-120", "\u2669 = 96\u2013120"),
        ("\u2669 = 96 \u2013 120", "\u2669 = 96\u2013120"),
        ("Dotted quarter = 60", "\u2669\u00b7 = 60"),
        ("eighth=180", "\u266a = 180"),
        ("half = 60", "\U0001d15e = 60"),
        ("Slowly", "Slowly"),
    ],
)
def test_tempo_is_printed_with_its_beat(chart, tempo, printed):
    assert Details(tempo=tempo).lines()[0][2] == f"Tempo: {printed}"
    _, lines, _ = details_page(chart, "--tempo", tempo)
    assert lines[0]["text"].startswith("Tempo:")


def test_tempo_changes_are_printed_in_free_space(chart):
    assert run(chart, "1 1=80 3=120 4=96", "--tempo", "half = 80-120") == 0
    with pdfplumber.open(chart.with_name("chart-bars.pdf")) as pdf:
        signs = [
            [w for w in page.extract_words(extra_attrs=["fontname"]) if "Bold" in w["fontname"]]
            for page in pdf.pages
        ]
        texts = [" ".join(w["text"] for w in words) for words in signs]
        first_page = pdf.pages[0].extract_words()
    assert texts == ["= 80 = 120", "= 96"]
    others = [w for w in first_page if w["text"] not in ("=", "80", "120")]
    for sign in signs[0]:
        for word in others:
            assert (
                sign["x1"] <= word["x0"] or word["x1"] <= sign["x0"]
                or sign["bottom"] <= word["top"] + 2 or word["bottom"] <= sign["top"] + 2
            )


def test_tempo_for_a_missing_chord_is_an_error(chart, capsys):
    assert run(chart, "9=120") == 1
    assert "there is no chord 9" in capsys.readouterr().err


def test_page_grows_when_the_top_margin_is_too_small(tmp_path):
    chart = make_pdf(tmp_path / "chart.pdf", [(50, 20, "G    D")])
    height, lines, bar = details_page(chart, "--song", "Boat", "--key", "G")
    assert height > 800
    assert lines[1]["bottom"] < lines[2]["top"]
    assert bar["top"] == pytest.approx(lines[2]["top"], abs=0.1)


def test_title_already_on_the_chart_is_not_repeated(tmp_path):
    page = [(50, 60, "BOAT - by The Rowers"), (50, 100, "G    D")]
    chart = make_pdf(tmp_path / "chart.pdf", page)
    _, lines, _ = details_page(
        chart, "--song", "Boat", "--artist", "The Rowers", "--tempo", "Slowly"
    )
    assert [line["text"] for line in lines[:2]] == [
        "Tempo: Slowly",
        "BOAT - by The Rowers",
    ]


def test_long_title_fits_the_page(chart):
    _, lines, _ = details_page(chart, "--song", "Wide Moment " * 15)
    assert lines[0]["x1"] < 600


def test_unprintable_details_are_explained(chart, capsys):
    assert run(chart, "1", "--song", "\u6b4c") == 1
    assert "cannot be printed" in capsys.readouterr().err
