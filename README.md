# pdf2xteink

Converts research paper PDFs into EPUBs that are actually readable on a small e-ink reader. I wrote it for the Xteink X4 Pro (4.3", 480 x 800), but the output is a normal EPUB.

A paper PDF on a 4" screen is either too small to read or a lot of zooming and panning. This rebuilds it as reflowable text and puts each figure, table and equation on its own screen-sized page.

<!-- photo: the same paper as a PDF vs. converted, on the X4 Pro -->

## What it does

- Reads one- and two-column layouts in the right order
- Splits the paper into chapters at section headings
- Crops each captioned figure and table into its own chapter (listed in the table of contents), rotated if it's wide, with extra pages for multi-panel figures
- Turns numbered equations into images so the math isn't garbled
- Maps unnamed math symbols through `glyphs.json` (`--label-glyphs` helps you add new ones)

## Install

```
pip install -r requirements.txt
```

Tested with Python 3.12. `fonttools` and `wordfreq` are optional.

## Usage

```
python pdf2xteink.py paper.pdf                # writes paper.epub next to it
python pdf2xteink.py *.pdf --out-dir epubs/
```

Useful options: `--figures simple` (no panel pages, smaller files), `--dither`, `--label-glyphs`, `--debug-dir DIR`. Run with `-h` for the full list.

On Windows you can drag PDFs onto `pdf2xteink.bat`. Set `OUT_DIR` in it to calibre's auto-add folder and converted papers go straight into your library.

## Limitations

- Needs a text layer (no OCR for scanned PDFs)
- Figures and tables are only found if they have a "Figure N" / "Table N" caption
- Inline math in sentences is plain text and can look rough
- It's rule-based and tuned on a handful of journals, so unusual layouts can still come out wrong

## Tests

```
pip install -r requirements-dev.txt
python -m pytest
```

`check.py` converts a folder of your own PDFs and prints what it found in each, for catching regressions.

## Credits

Example photos use Jeon et al., "Solving the Needle-in-a-Haystack Problem in Mammography Vision-Language Model with Differentiable Subset Sampling", [arXiv:2609.03085](https://arxiv.org/abs/2609.03085), CC BY 4.0.

MIT License.
