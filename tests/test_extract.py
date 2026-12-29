import json

import pytest
from reportlab.pdfgen.canvas import Canvas

from chord_barlines.cli import main
from chord_barlines.extract import NoTextError, extract_chords, parse_chord

PAGE = (600, 800)


def make_pdf(path, *pages):
    """Write a PDF. Each page is a list of (x, baseline from top, text)."""
    canvas = Canvas(str(path), pagesize=PAGE)
    for page in pages:
        canvas.setFont("Courier", 10)  # every character is 6 points wide
        for x, y, text in page:
            canvas.drawString(x, PAGE[1] - y, text)
        canvas.showPage()
    canvas.save()
    return path


@pytest.mark.parametrize(
    "token",
    "A Am F# Bb C#m7 Cmaj7 CM7 Dsus4 E7sus4 Gadd9 D/F# Am7/G C6/9 Bm7b5 "
    "E7#9 G7(b9) Cdim Caug C+ F#m7-5 Dm(maj7) Amin7 C° Bø7".split(),
)
def test_chords(token):
    assert parse_chord(token) == token


@pytest.mark.parametrize(
    "token", "H I Add Bad Dad Face Big Come Go Aim Amen Do C/H a am".split()
)
def test_words_are_not_chords(token):
    assert parse_chord(token) is None


@pytest.mark.parametrize(
    "token, name", [("[Am]", "Am"), ("(G)", "G"), ("B♭", "Bb"), ("F♯m", "F#m"), ("G*", "G")]
)
def test_normalised_names(token, name):
    assert parse_chord(token) == name


def test_positions_and_numbering_across_pages(tmp_path):
    pdf = make_pdf(
        tmp_path / "chart.pdf",
        [(50, 100, "G    D/F#"), (50, 114, "A paper boat goes by")],
        [(80, 100, "Em")],
    )
    result = extract_chords(pdf)

    assert result.page_sizes == [PAGE, PAGE]
    assert [(c.number, c.name, c.page, c.line) for c in result.chords] == [
        (1, "G", 1, 1),
        (2, "D/F#", 1, 1),
        (3, "Em", 2, 1),
    ]
    g, d, em = result.chords
    assert (g.x0, g.x1) == (50, 56)
    assert (d.x0, d.x1) == (80, 104)
    assert em.x0 == 80
    assert g.top < 100 < g.bottom
    assert g.bottom - g.top == pytest.approx(10, abs=0.1)


def test_lyrics_starting_with_chord_like_words_are_ignored(tmp_path):
    pdf = make_pdf(
        tmp_path / "chart.pdf", [(50, 100, "Am I late"), (50, 114, "A bird")]
    )
    result = extract_chords(pdf)
    assert result.chords == []
    assert result.skipped == []


def test_labels_bars_and_repeats_are_allowed(tmp_path):
    pdf = make_pdf(tmp_path / "chart.pdf", [(50, 100, "Intro: | G | N.C. | C | x2")])
    assert [c.name for c in extract_chords(pdf).chords] == ["G", "C"]


def test_partly_recognised_line_is_reported(tmp_path):
    pdf = make_pdf(tmp_path / "chart.pdf", [(50, 100, "G Hmm C D")])
    result = extract_chords(pdf)
    assert result.chords == []
    assert [(s.page, s.line) for s in result.skipped] == [(1, 1)]


def test_pdf_without_text(tmp_path):
    with pytest.raises(NoTextError):
        extract_chords(make_pdf(tmp_path / "scan.pdf", []))


def test_cli_json_has_no_lyrics(tmp_path, capsys):
    pdf = make_pdf(tmp_path / "chart.pdf", [(50, 100, "G"), (50, 114, "Paper boat")])
    assert main(["extract", str(pdf), "--json"]) == 0
    out = capsys.readouterr().out
    assert json.loads(out)["chords"][0]["name"] == "G"
    assert "Paper" not in out


def test_cli_reports_bad_files(tmp_path, capsys):
    bad = tmp_path / "bad.pdf"
    bad.write_text("not a pdf")
    assert main(["extract", str(bad)]) == 1
    assert main(["extract", str(tmp_path / "missing.pdf")]) == 1
    assert capsys.readouterr().err.count("error:") == 2
