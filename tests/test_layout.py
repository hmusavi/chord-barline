import pdfplumber
import pypdfium2
import pytest
from pypdf import PdfWriter
from test_extract import make_pdf

from chord_barlines import app
from chord_barlines.chat import Session
from chord_barlines.clean import FOOTER
from chord_barlines.cli import main
from chord_barlines.layout import Layout

VERSE = [
    (50, 100 + 30 * n + 13 * row, text)
    for n in range(20)
    for row, text in enumerate(("G    D", "A paper boat goes by"))
]


def visible(path):
    """The visible lines of each page: hidden parts of a page do not count."""
    document = pypdfium2.PdfDocument(path)
    try:
        return [
            [line.strip() for line in page.get_textpage().get_text_bounded().splitlines()]
            for page in document
        ]
    finally:
        document.close()


def last_line(lines):
    return " ".join(lines[-1].split())


def shown(path, text):
    """(page, left, size) of each letter that starts the text, if on the page."""
    found = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            for word in page.search(text):
                char = word["chars"][0]
                if 0 <= char["top"] and char["bottom"] <= page.height:
                    found.append((page.page_number, char["x0"], char["size"]))
    return found


def ink(path):
    """Printed rows and columns of each page, in points."""
    document = pypdfium2.PdfDocument(path)
    try:
        return [
            page.render(scale=1).to_pil().convert("L").point(lambda v: 255 * (v < 200)).getbbox()
            for page in document
        ]
    finally:
        document.close()


def pages(path):
    with pdfplumber.open(path) as pdf:
        return [(page.width, page.height) for page in pdf.pages]


def test_text_is_enlarged_onto_more_pages_of_the_same_size(tmp_path):
    session = Session(make_pdf(tmp_path / "chart.pdf", VERSE))
    session.set_bar_list("1 3")
    assert pages(session.output_pdf) == [(600, 800)]
    session.set_layout(Layout(150))
    for path in (session.output_pdf, session.output_numbered):
        assert pages(path) == [(600, 800)] * 2
        assert {round(size, 1) for _, _, size in shown(path, "paper")} == {15}
        for left, top, right, bottom in ink(path):
            assert left >= 15 and top >= 25 and right <= 585 and bottom <= 790
    assert session.bar_list() == "1\n3"
    session.set_layout(Layout())
    assert pages(session.output_pdf) == [(600, 800)]


def test_a_wide_line_is_enlarged_only_as_far_as_it_fits(tmp_path):
    chart = [(50, 100, "G    D"), (50, 113, "A paper boat"), (50, 140, "Em"), (50, 153, "wide " * 16)]
    session = Session(make_pdf(tmp_path / "c.pdf", chart), layout=Layout(150))
    assert shown(session.output_pdf, "paper")[0][2] == pytest.approx(15, abs=0.1)
    assert 10 < shown(session.output_pdf, "wide")[0][2] < 13
    assert ink(session.output_pdf)[0][2] <= 583


def test_page_numbers(tmp_path):
    path = make_pdf(tmp_path / "c.pdf", VERSE, VERSE)
    session = Session(path, layout=Layout(page_numbers=True))
    for output in (session.output_pdf, session.output_numbered):
        assert [last_line(lines) for lines in visible(output)] == [
            f"{FOOTER} \u2022 1 / 2",
            f"{FOOTER} \u2022 2 / 2",
        ]
    session.set_layout(Layout(150, True))
    assert [last_line(lines) for lines in visible(session.output_pdf)] == [
        f"{FOOTER} \u2022 {n} / 3" for n in range(1, 4)
    ]


def test_footer_avoids_other_text(tmp_path):
    path = make_pdf(tmp_path / "c.pdf", [*VERSE, (280, 785, "Footer text")])
    session = Session(path, layout=Layout(page_numbers=True))
    [(_, x, _)] = shown(session.output_pdf, FOOTER)
    assert x > 400


def test_rotated_page_keeps_the_old_layout(tmp_path):
    path = make_pdf(tmp_path / "c.pdf", VERSE, [(50, 100, "Notes")])
    writer = PdfWriter(clone_from=path)
    writer.pages[1].rotate(90)
    writer.write(path)
    session = Session(path)
    before = session.output_pdf.read_bytes()
    with pytest.raises(app.gr.Error, match="rotated"):
        app.apply_layout(session, 150, False)
    assert session.layout == Layout()
    assert len(session.output_pdf.read_bytes()) == len(before)


def test_app_and_command_line(tmp_path):
    path = make_pdf(tmp_path / "c.pdf", VERSE)
    session = app.open_chart(str(path), 150, True)[0]
    assert session.layout == Layout(150, True)
    assert len(app.apply_layout(session, 100, False)[0]) == 1
    assert len(app.apply_layout(session, 150, False)[0]) == 2

    (tmp_path / "bars.txt").write_text("1 3")
    options = ["--text-size", "150", "--page-numbers"]
    assert main(["draw", str(path), str(tmp_path / "bars.txt"), *options]) == 0
    assert main(["number", str(path), *options]) == 0
    for name in ("c-bars.pdf", "c-numbered.pdf"):
        assert visible(tmp_path / name)[1][-1].endswith("2 / 2")
