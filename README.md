# pdf2xteink

pdf2xteink converts research-paper PDFs into EPUB books that read well on the
Xteink X4 Pro, a small e-ink reader.

## Why

The Xteink X4 Pro is a pocket-sized e-ink reader with a screen of about 4 inches
(480 x 800 pixels in portrait, about 220 pixels per inch). It reads EPUB books,
which reflow their text to fit the screen.

A research paper PDF does not reflow. It is a fixed US Letter or A4 page, often
set in two columns with small type. On a 4-inch screen you either see the whole
page with text too small to read, or you zoom in and pan around every page, and
e-ink screens redraw slowly, so panning is tiring. Figures, tables and equations
are the worst part: they are wide, detailed and cut by the screen edge.

pdf2xteink rebuilds the paper as an EPUB: the text becomes reflowable paragraphs
in reading order, and every figure, table and display equation becomes an image
sized and contrast-adjusted for the 480 x 800 e-ink screen.

## Before and after

<!-- Replace the two placeholder lines below with your photos, for example:
     ![The PDF on the X4 Pro](docs/before.jpg)
     ![The converted EPUB on the X4 Pro](docs/after.jpg) -->

Photo placeholder: the example paper's PDF opened on the X4 Pro.

Photo placeholder: the same page after conversion with pdf2xteink.

The photos show the example paper credited in [Example](#example), converted
by pdf2xteink.

## How it works

```
 paper.pdf
     |
     v
 1. Read characters, fonts and positions (pdfplumber)
     |
     +--> Two-column detection: find the empty gutter at the page centre once
     |    per paper, build lines per column, read left column then right.
     |
     +--> Glyph mapping: math symbols stored without a Unicode character are
     |    looked up by font and glyph name in glyphs.json. Unknown ones can be
     |    confirmed with --label-glyphs; any still unknown become small images.
     |
     v
 2. Classify every line: body text, heading, caption, math, footnote, ...
     |
     v
 3. Find regions on each page
     |
     +--> Figures and tables: start at a "Figure N" / "Table N" caption and
     |    grow a box in the caption's column up to the surrounding text.
     |       |
     |       +--> Table made of plain text (prose, code)? Keep it as text.
     |       |
     |       +--> Otherwise crop it as an image: a caption page, then the full
     |            figure on one screen (rotated 90 degrees if wider than tall),
     |            then one screen per panel if it splits into 2 to 6 panels.
     |
     +--> Display equations: runs of math lines, cropped as images so the
          math is not garbled by text extraction. Equation numbers are kept.
     |
     v
 4. Build the text flow
     |
     +--> Chapter splitting: a new chapter at every top-level section heading;
     |    subsections become headings inside the chapter.
     |
     +--> Paragraphs, joined hyphenated words, references, footnotes, and a
          short link in the text where each figure or table was.
     |
     v
 5. Write paper.epub: chapters, then a "Figures and tables" section with one
    chapter per figure and table, all listed in the table of contents.
```

The images are grayscale with extra contrast so that thin lines survive on
e-ink. Rotated figure pages are meant to be read with the reader turned
clockwise.

## Install

You need Python 3 (tested with Python 3.12). Download or clone this repository,
open a terminal in its folder and run:

```
pip install -r requirements.txt
```

This installs:

| Package | Needed | What it is used for |
|---|---|---|
| pdfplumber | yes | Reading text, fonts and positions from the PDF. |
| pillow | yes | Cropping, rotating and adjusting images. |
| numpy | yes | Fast pixel operations on the images. |
| fonttools | optional | Identifying math symbols the PDF stores without a Unicode character. Needed for `--label-glyphs`. |
| wordfreq | optional | Better joining of words split by a hyphen at a line break. Without it, only the paper's own words are used and unknown splits keep their hyphen. |

To skip an optional package, delete its line from `requirements.txt` before
installing.

## Usage

### Command line

```
python pdf2xteink.py paper.pdf                  # writes paper.epub next to the PDF
python pdf2xteink.py a.pdf b.pdf c.pdf          # several at once
python pdf2xteink.py *.pdf --out-dir epubs/     # all EPUBs into one folder
python pdf2xteink.py paper.pdf -o reader.epub   # explicit output name (one PDF only)
```

| Option | Effect |
|---|---|
| `-o, --out FILE` | Output file (only with a single PDF). |
| `--out-dir DIR` | Write every EPUB into `DIR` instead of next to its PDF. |
| `--figures simple` | A caption page plus one full-figure page per figure. Smallest files. |
| `--figures panels` | Default. Also one page per panel for figures that split into 2 to 6 panels. |
| `--dither` | Reduce images to 4 gray levels with dithering. |
| `--label-glyphs` | Do not convert. Instead, list the paper's math symbols that have no known Unicode mapping, write a contact sheet `<paper>_glyphs.png` with shape guesses, and ask you to confirm each one into `glyphs.json`. Needs fonttools. |
| `--debug-dir DIR` | Also save every generated image as PNG, plus `figureN_panels.png` showing the detected panel boxes. |

If one PDF fails, its error is printed and the other PDFs still convert. The
exit code is non-zero if any PDF failed. Each EPUB is first written as
`name.epub.part` and renamed to `name.epub` when it is complete.

### Math symbols the PDF does not name

Some PDFs store math symbols without saying which character they are.
`glyphs.json` maps them by font and glyph name. It ships with the Mathematical
Pi fonts (used by AIP and Elsevier journals) and TeX's math fonts. For a new
paper, run

```
python pdf2xteink.py --label-glyphs paper.pdf
```

to see any symbols that are still unknown or only guessed, and confirm them
once. Every later conversion uses the stored mappings.

### Windows: drag and drop

Drop one or more PDFs onto `pdf2xteink.bat`. Each EPUB is written next to its
PDF, and the window stays open at the end so you can read any errors.

Two settings at the top of `pdf2xteink.bat` (open it in a text editor):

- `OUT_DIR`: set it to collect all EPUBs in one folder (see calibre below).
- `PYTHON`: the Python to run. If Windows cannot find `python` when you drop
  files, put the full path to `python.exe` here.

File names with spaces and parentheses work. A file name that contains `&` but
no spaces is passed unquoted by Windows Explorer and will not work.

### calibre auto-add

calibre can watch a folder and import every e-book that appears in it. To send
converted papers straight into your calibre library:

1. In calibre, open Preferences > Adding books > Automatic adding, and choose a
   folder to watch, for example `C:\Users\you\calibre-auto-add`.
2. Set the same folder in `pdf2xteink.bat`:

   ```
   set "OUT_DIR=C:\Users\you\calibre-auto-add"
   ```

3. Drop PDFs on the `.bat`. calibre picks up each finished EPUB, adds it to
   your library and removes it from the watched folder.

Because files are only renamed to `.epub` when complete, calibre never imports
a half-written file. From calibre you can send the books to the reader as usual.

## Example

The paper used for the example and the photos is open access on arXiv:

```
curl -L -o jeon2026.pdf https://arxiv.org/pdf/2609.03085v2
python pdf2xteink.py jeon2026.pdf
```

This writes `jeon2026.epub` and prints a summary of the chapters, figures,
tables and equations it found.

Credit: Young Seok Jeon, Beatrice Brown-Mulry, Rohan Satya Isaac, Anjana
Dissanayaka, Theo Dapamede, Mohammadreza Chavoshi, Judy Gichoya and Hari
Trivedi, "Solving the Needle-in-a-Haystack Problem in Mammography
Vision-Language Model with Differentiable Subset Sampling", arXiv:2609.03085v2,
2026, https://doi.org/10.48550/arXiv.2609.03085. Licensed under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The paper is not
included in this repository; the photos show it converted to EPUB by
pdf2xteink.

## Limitations

- **Needs a text layer.** Scanned PDFs (images of pages) are not supported;
  there is no OCR.
- **One or two columns.** Three-column layouts and posters are not handled.
- **Figures and tables need a caption** starting with "Figure N", "Fig. N" or
  "Table N" (Arabic or Roman numerals). Graphics without a caption are left out.
- **Inline math** inside sentences is extracted as text and can look rough.
  Display equations are found from math fonts (Computer Modern, MathTime and
  others) or from an equation number set off at the column edge; equations set
  entirely in an ordinary text font without a number may stay as text.
- **Pseudocode and algorithm boxes without a caption** are not recognised;
  their lines can end up as small text fragments or partial equation images.
- **Panel splitting** needs white gaps between panels. Figures whose panels
  touch, or grids of more than 6 panels, stay as one page. Panel letters
  printed outside the panel can be cut off the panel pages; the full figure
  page always shows them.
- **Heuristic layout analysis.** The rules were tuned on CVPR, IEEE, Medical
  Physics, Spandidos and arXiv papers. Unusual journal styles can still give
  wrong headings or reading order.

## Development

Install the test packages and run the tests:

```
pip install -r requirements-dev.txt
python -m pytest
```

The test in `tests/test_convert.py` builds a small PDF (a heading, a paragraph
and a captioned figure) and checks that the EPUB contains the chapter and the
figure.

`check.py` is a regression tool for layout changes. The repository contains no
papers, so bring your own: put PDFs in `test_papers/` (or any folder) and run

```
python check.py                # test_papers/ next to the script
python check.py my_papers      # another folder
```

It converts every PDF and prints a table of chapters, headings, figures, tables
and equations found, next to the expected figure and table counts. Expected
counts come from `confirmed.json` if you have counted some papers by hand (the
format is described at the top of `check.py`), otherwise from the figure and
table numbers mentioned in the paper's text. `test_papers/`, `out/` and
`confirmed.json` are ignored by git.

## License

pdf2xteink is released under the MIT License. See [LICENSE](LICENSE).

The dependencies are installed separately by pip and keep their own licenses:
pdfplumber, pdfminer.six, fonttools and Pillow (MIT and MIT-CMU), pypdfium2
(BSD-3-Clause / Apache-2.0), numpy (BSD-3-Clause) and wordfreq (Apache-2.0).
The word frequency data that comes with the wordfreq package is licensed
CC BY-SA 4.0; it is not included in this repository.
