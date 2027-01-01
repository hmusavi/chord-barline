import pdfplumber
import pytest
from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas
from test_extract import PAGE, make_pdf

from chord_barlines.chat import Session
from chord_barlines.clean import FOOTER, open_chart

SONG = [(50, 200, "[Verse 1]"), (50, 220, "G    D"), (50, 233, "A paper boat goes by")]


def cleaned(tmp_path, path):
    """The text of each page after cleaning, one string per line."""
    source, _, complete = open_chart(path, tmp_path)
    assert complete
    with pdfplumber.open(source) as pdf:
        return [page.extract_text().splitlines() for page in pdf.pages]


def test_only_the_song_is_left(tmp_path):
    path = tmp_path / "c.pdf"
    canvas = Canvas(str(path), pagesize=PAGE)
    logo = ImageReader(Image.new("RGB", (40, 40), "red"))
    canvas.beginForm("frame")
    canvas.drawImage(logo, 10, 10, 40, 40)
    canvas.setFont("Courier", 10)
    canvas.drawString(50, 540, "Em   C")
    canvas.drawString(50, 527, "And down the stream")
    canvas.endForm()
    canvas.setFont("Courier", 10)
    canvas.drawImage(logo, 500, 700, 40, 40)
    canvas.rect(40, 500, 500, 200)
    canvas.line(40, 690, 560, 690)
    for x, y, text in [(50, 60, "Paper Boat"), *SONG, (50, 750, "Copyright 2020 Someone")]:
        canvas.drawString(x, PAGE[1] - y, text)
    canvas.drawString(400, PAGE[1] - 233, "Tutorial")
    canvas.linkURL("https://example.com", (398, PAGE[1] - 236, 450, PAGE[1] - 222))
    canvas.doForm("frame")
    canvas.showPage()
    canvas.drawImage(logo, 100, 100, 400, 400)  # a page with only a picture
    canvas.showPage()
    canvas.save()

    song = ["Paper Boat", "[Verse 1]", "G D", "A paper boat goes by"]
    song += ["Em C", "And down the stream"]
    assert cleaned(tmp_path, path) == [song]
    session = Session(path)
    for output in (session.output_pdf, session.output_numbered):
        data = output.read_bytes()
        assert b"/Subtype /Image" not in data and b"example.com" not in data
        with pdfplumber.open(output) as pdf:
            [page] = pdf.pages
            assert not (page.images or page.rects or page.lines or page.curves or page.annots)
            assert page.extract_text().splitlines()[-1].startswith(FOOTER)


def test_headers_and_page_numbers_go_but_the_song_stays(tmp_path):
    def page(number, words):
        return [(250, 30, f"My songbook {number}"), *SONG, (50, 700, "Em"), (50, 713, words),
                (300, 780, f"- {number} -")]  # fmt: skip

    path = make_pdf(tmp_path / "c.pdf", page(1, "Oh"), page(2, "Oh"))
    song = ["[Verse 1]", "G D", "A paper boat goes by", "Em", "Oh"]
    assert cleaned(tmp_path, path) == [song, song]


@pytest.mark.parametrize("copies", [1, 2])
def test_opening_an_output_does_not_repeat_the_footer(tmp_path, copies):
    first = Session(make_pdf(tmp_path / "c.pdf", *[SONG] * copies))
    second = Session(first.output_pdf)
    with pdfplumber.open(second.output_pdf) as pdf:
        assert [page.extract_text().count(FOOTER) for page in pdf.pages] == [1] * copies


def test_white_text_on_a_dark_picture_is_printed_black(tmp_path):
    path = tmp_path / "c.pdf"
    canvas = Canvas(str(path), pagesize=PAGE)
    canvas.rect(0, 0, *PAGE, fill=1)
    canvas.setFillColorRGB(1, 1, 1)
    canvas.setFont("Courier", 10)
    for x, y, text in SONG:
        canvas.drawString(x, PAGE[1] - y, text)
    canvas.save()
    source, chart, _ = open_chart(path, tmp_path)
    with pdfplumber.open(source) as pdf:
        assert not pdf.pages[0].rects
        image = pdf.pages[0].to_image().original.convert("L")
    chord = chart.chords[0]
    box = (chord.x0, chord.top, chord.x1, chord.bottom)
    assert image.crop([round(v) for v in box]).getextrema()[0] < 150


def test_only_the_chords_are_blue(tmp_path):
    path = tmp_path / "c.pdf"
    canvas = Canvas(str(path), pagesize=PAGE)
    canvas.setFont("Courier", 10)
    canvas.setFillColorRGB(0.5, 0, 0)
    for x, y, text in [*SONG, (50, 260, "Outro:"), (100, 260, "Em  C"), (50, 290, "The end")]:
        canvas.drawString(x, PAGE[1] - y, text)
    canvas.save()
    session = Session(path)
    for output in (session.output_pdf, session.output_numbered):
        with pdfplumber.open(output) as pdf:
            colours = {}
            for char in pdf.pages[0].chars:
                if "Courier" in char["fontname"] and char["text"].strip():
                    colour = tuple(round(v, 2) for v in char["non_stroking_color"])
                    colours[colour] = colours.get(colour, "") + char["text"]
        assert colours == {
            (0.5, 0, 0): "[Verse1]ApaperboatgoesbyOutro:Theend",
            (0, 0.2, 0.9): "GDEmC",
        }
