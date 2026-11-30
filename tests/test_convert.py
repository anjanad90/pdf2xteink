"""End-to-end test: build a tiny paper as a PDF, convert it, and check the EPUB.

The PDF is generated inside the test with reportlab, so the repository does not
need to contain any PDF files. Run from the repository folder with:

    python -m pytest
"""

import os
import sys
import zipfile

from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen import canvas

# Make "import pdf2xteink" work: the script lives one folder above this test.
REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_DIR)

import pdf2xteink  # noqa: E402  (must come after the sys.path change above)

# Page layout in PDF points (1 point = 1/72 inch). (0, 0) is the bottom-left corner.
PAGE_W, PAGE_H = letter          # 612 x 792
MARGIN = 72                      # one-inch margins
TEXT_W = PAGE_W - 2 * MARGIN
BODY_FONT, BODY_SIZE, LEADING = "Times-Roman", 10, 12

PARAGRAPH = ("E-ink readers have small screens, so a fixed page layout is hard to read. "
             "This paragraph is ordinary body text that the converter should keep as "
             "reflowable text in the first chapter of the book. ") * 4


def draw_paragraph(c, text, y):
    """Draw text wrapped to the text width, starting at height y. Returns the y below it."""
    for line in simpleSplit(text, BODY_FONT, BODY_SIZE, TEXT_W):
        c.setFont(BODY_FONT, BODY_SIZE)
        c.drawString(MARGIN, y, line)
        y -= LEADING
    return y - LEADING           # blank line after the paragraph


def draw_figure(c, y_top, height):
    """Draw a simple bar chart (boxes and lines, no text) whose top edge is at y_top."""
    x0, y0 = MARGIN + 60, y_top - height
    width = TEXT_W - 120
    c.setLineWidth(1.5)
    c.rect(x0, y0, width, height)                       # frame
    for i, h in enumerate([0.3, 0.7, 0.5, 0.9, 0.6]):   # five filled bars
        bar_w = width / 7
        c.rect(x0 + (i + 1) * bar_w, y0, bar_w * 0.6, h * (height - 10), fill=1)


def make_test_pdf(path):
    """Write a one-page paper: title, a numbered heading, a paragraph, a figure with caption."""
    c = canvas.Canvas(path, pagesize=letter)
    y = PAGE_H - MARGIN

    c.setFont("Times-Bold", 16)                        # title, larger than everything else
    c.drawString(MARGIN, y, "A Small Test Paper")
    y -= 36

    c.setFont("Times-Bold", 12)                        # level-1 heading -> new chapter
    c.drawString(MARGIN, y, "1 Introduction")
    y -= 20

    y = draw_paragraph(c, PARAGRAPH, y)

    fig_height = 150
    draw_figure(c, y, fig_height)
    y -= fig_height + 16

    c.setFont(BODY_FONT, BODY_SIZE)                    # caption directly below the figure
    c.drawString(MARGIN, y, "Figure 1: A bar chart drawn for this test.")
    y -= 2 * LEADING

    draw_paragraph(c, PARAGRAPH, y)                    # more text after the figure
    c.showPage()
    c.save()


def test_heading_and_figure_reach_the_epub(tmp_path):
    # tmp_path is a fresh empty folder that pytest creates (and later deletes) for this test.
    pdf_path = str(tmp_path / "paper.pdf")
    epub_path = str(tmp_path / "paper.epub")
    make_test_pdf(pdf_path)

    stats = pdf2xteink.convert(pdf_path, epub_path)
    assert stats["figures"] == 1

    # An EPUB is a zip file, so we can open it and look at the files inside.
    with zipfile.ZipFile(epub_path) as z:
        names = z.namelist()
        nav = z.read("OEBPS/nav.xhtml").decode("utf-8")

    # The heading became a chapter in the table of contents.
    assert "Introduction" in nav

    # The figure got its own chapter page and a cropped image.
    assert "OEBPS/figure1.xhtml" in names
    assert "OEBPS/img/figure1.jpg" in names
