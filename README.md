# pdf2xteink

Converts research-paper PDFs into EPUBs that read well on a small e-ink reader,
tuned for the Xteink X4 Pro (480 × 800 pixels, portrait).

A paper PDF is a fixed page layout; on a 4-inch screen it means constant zooming
and panning. pdf2xteink rebuilds the paper as reflowable text and gives figures,
tables and equations their own e-ink friendly images.

## What it does

- **Text**: reflowable paragraphs in reading order, also for two-column papers.
  Hyphenated line breaks are joined (`convolu-tional` → `convolutional`) while
  real hyphens are kept (`R-CNN`, `state-of-the-art`).
- **Chapters**: one per top-level section, with subsections as headings, so the
  table of contents mirrors the paper (numbered, IEEE `III.`/`A.` and Medical
  Physics `II.A.` styles are recognised). Title and abstract form the first
  chapter; page-1 footnotes (affiliations, received dates, licence) go under
  *Notes* there.
- **Figures and tables**: each gets its own chapter, listed in the table of
  contents under *Figures and tables*:
  1. a caption page,
  2. the whole figure on one screen, rotated 90° when it is wider than tall
     (turn the reader clockwise),
  3. with `--figures panels` (default), one screen per panel when the figure
     splits cleanly into 2–6 panels.

  Images are grayscale with extra contrast so thin lines survive e-ink. In the
  text, a short "▸ Figure N" link marks where the figure was. Tables that are
  really prose or code listings stay as text.
- **Equations**: display equations are cropped as images, so the math is not
  garbled by text extraction; their numbers are kept.
- **References**: one entry per reference (`[12]`, `12.` and raised-number
  styles).

## Install

Python 3 (developed and tested with Python 3.12).

```
pip install pdfplumber pillow numpy wordfreq fonttools
```

`fonttools` is optional but recommended: it identifies math symbols that the PDF stores without a Unicode mapping (via standard glyph names and the fonts' built-in encodings; see `glyphs.json`). `wordfreq` is optional. It improves joining of hyphenated line breaks for words
that appear only once in the paper; without it, only the paper's own vocabulary
is used and unknown splits keep their hyphen.

## Usage

```
python pdf2xteink.py paper.pdf                  # writes paper.epub next to the PDF
python pdf2xteink.py a.pdf b.pdf c.pdf          # several at once
python pdf2xteink.py *.pdf --out-dir epubs/     # all EPUBs into one folder
python pdf2xteink.py paper.pdf -o reader.epub   # explicit output name (one PDF)
```

### Options

| Option | Effect |
|---|---|
| `-o, --out FILE` | Output file (only with a single PDF). |
| `--out-dir DIR` | Write every EPUB into `DIR` instead of next to its PDF. |
| `--figures simple` | Caption page plus one full-figure page per figure. Smallest files. |
| `--figures panels` | Default. Also one page per panel for figures that split into 2–6 panels. |
| `--dither` | Reduce images to 4 gray levels with dithering. |
| `--label-glyphs` | Instead of converting: list the paper's math glyphs that have no known Unicode mapping (or only an inferred one), write a contact sheet `<paper>_glyphs.png` with shape guesses, and, in a terminal, ask you to confirm each one into `glyphs.json`. Needs `fonttools`. |
| `--debug-dir DIR` | Also save every generated image as PNG, plus `figureN_panels.png` showing the detected panel boxes. |

A PDF that fails to convert prints its error and the others still convert; the
exit code is non-zero if any failed. EPUBs are written as `name.epub.part` and
renamed when complete.

## Math symbols the PDF doesn't name

Some PDFs store math symbols without saying which character they are. `glyphs.json`
maps them by font and glyph name; it ships with the Mathematical Pi glyphs (used by AIP
and Elsevier journals) and TeX's math fonts. For a new paper, run

```
python pdf2xteink.py --label-glyphs paper.pdf
```

to see any symbols that are still unknown, or only guessed from a naming pattern, and
confirm them once. Every later conversion uses the stored mappings.

## Windows: drag and drop

Drop one or more PDFs onto `pdf2xteink.bat`. Each EPUB is written next to its PDF
and the window stays open at the end so you can read any errors.

Two settings at the top of the `.bat`:

- `OUT_DIR`: set it to collect all EPUBs in one folder (see calibre below).
- `PYTHON`: the Python to run. If Explorer can't find `python`, put the full
  path to `python.exe` here.

File names with spaces and parentheses work. A file name that contains `&` but no
spaces is passed unquoted by Explorer and will not work.

## calibre auto-add

calibre can watch a folder and import every e-book that appears in it:

1. In calibre, open *Preferences → Adding books → Automatic adding* and choose a
   folder to watch (for example `C:\Users\you\calibre-auto-add`).
2. Set the same folder in `pdf2xteink.bat`:

   ```
   set "OUT_DIR=C:\Users\you\calibre-auto-add"
   ```

3. Drop PDFs on the `.bat`. calibre picks up each finished EPUB and adds it to
   your library (calibre removes files from the watched folder once added).

Because files are only renamed to `.epub` when complete, calibre never sees a
half-written file. From calibre you can send the books to the reader as usual.

## Known limits

- **Needs a text layer.** Scanned PDFs (images of pages) are not supported; there
  is no OCR.
- **One or two columns.** Three-column layouts and posters are not handled.
- **Figures and tables need a caption** starting with "Figure N", "Fig. N" or
  "Table N" (Arabic or Roman numerals). Uncaptioned graphics are left out.
- **Inline math** inside sentences is extracted as text and can look rough.
  Display equations are found from math fonts (Computer Modern, MathTime, ...)
  or an equation number set off at the column edge; equations set entirely in
  ordinary Times without a number may stay as text.
- **Pseudocode / algorithm boxes without a caption** are not recognised; their
  lines can end up as small text fragments or partial equation images.
- **Panel splitting** needs white gutters between panels. Figures whose panels
  touch, or grids of more than 6 panels, stay as one page. Panel letters printed
  outside the panel (in the gutter) can be cut off the panel pages; the full
  figure page always shows them.
- **Heuristic layout analysis.** It is tuned on a set of CVPR, IEEE, Medical
  Physics, Spandidos and arXiv papers; unusual journal styles can still produce
  wrong headings or reading order.

## Development

`check.py` converts every PDF in `test_papers/` (or a folder given as argument)
and prints a table of chapters, headings, figures, tables and equations, compared
with hand-confirmed counts.
