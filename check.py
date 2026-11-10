"""Regression check: convert every PDF in a folder and print a results table.

  python check.py                     # test_papers/; EPUBs go to out/check/
  python check.py holdout_papers      # another folder; EPUBs go to out/check_holdout_papers/
  python check.py --expected          # also list the caption numbers behind "expected"

Columns
  chap / head        chapters in the EPUB / heading lines found (title excluded)
  fig / tab / eq     figures, tables, display equations exported
  exp f/t            expected figures/tables: confirmed by hand (CONFIRMED) for the
                     test papers, otherwise estimated independently of the converter
                     as the highest number seen after "Figure"/"Fig."/"Table"
                     (Arabic or Roman) anywhere in the PDF's words
  merged             body-size lines that still span both columns (should be 0; two-column papers only)
  X                  the conversion crashed; the error is listed under the table
"""

import argparse
import glob
import io
import os
import re
import sys
import traceback
from contextlib import redirect_stdout

import pdfplumber

import pdf2xteink as P

ROMAN = {"I": 1, "V": 5, "X": 10, "L": 50}

# Figure/table counts confirmed by hand for test_papers/ (paper -> (figures, tables)).
# For other papers the "exp" columns fall back to the caption-text estimate.
CONFIRMED = {
    "dai_2017": (8, 7), "du_2023": (3, 4), "graham_2017": (3, 6), "logullo_2022": (4, 2),
    "zhu_2018": (5, 7), "jeon_2026": (5, 13), "sechopoulos_2013": (7, 0), "sidky_2009": (17, 0),
}


def roman(s):
    total, prev = 0, 0
    for ch in reversed(s):
        v = ROMAN[ch]
        total = total - v if v < prev else total + v
        prev = max(prev, v)
    return total


def short_name(path):
    b = os.path.basename(path)
    year = re.search(r"\b(19|20)\d\d\b", b)
    return b.split()[0].lower() + ("_" + year.group(0) if year else "")


def expected_counts(pdf):
    """Figure/table numbers mentioned anywhere, from pdfplumber words (column-safe).
    Tightly set PDFs glue words ("Figure3:", "TABLEI"), so match on the joined text."""
    nums = {"figure": set(), "table": set()}
    pat = re.compile(r"\b(Figure|Fig\.|FIGURE|FIG\.|Table|TABLE|Tab\.)\s?"
                     r"(?:(\d{1,2})(?!\d)|([IVX]{1,5})(?![A-Za-z]))")
    for p in pdf.pages:
        text = " ".join(w["text"] for w in p.extract_words())
        for m in pat.finditer(text):
            if re.search(r"(Appendix|Supplementary|Supplemental)\s*$", text[:m.start()]):
                continue          # material outside this PDF
            kind = "table" if m.group(1).lower().startswith("tab") else "figure"
            nums[kind].add(int(m.group(2)) if m.group(2) else roman(m.group(3)))
    return nums


def merged_lines(pages, body_size):
    """Body-size lines with a wide gap at the page centre and real text on both sides."""
    count = 0
    if not pages or pages[0].get("gutter") is None:
        return 0                     # one-column paper: wide gaps near the centre are not merges
    for pg in pages:
        mid = pg["w"] / 2
        for l in pg["lines"]:
            if l.kind == "header" or abs(l.size() - body_size) >= 0.8:
                continue
            cs = l.all_chars()
            for a, b in zip(cs, cs[1:]):
                if b["x0"] - a["x1"] > 0.6 * body_size and a["x1"] < mid + 25 and b["x0"] > mid - 25:
                    if a["x1"] - l.x0 > 0.25 * pg["w"] and l.x1 - b["x0"] > 0.25 * pg["w"]:
                        count += 1
                    break
    return count


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", nargs="?", default="test_papers", help="folder of PDFs (default test_papers)")
    ap.add_argument("--expected", action="store_true", help="list caption numbers found")
    ap.add_argument("--out", help="where the EPUBs go (default out/check, or out/check_<folder>)")
    a = ap.parse_args()
    name = os.path.basename(os.path.normpath(a.folder))
    a.out = a.out or ("out/check" if name == "test_papers" else f"out/check_{name}")
    os.makedirs(a.out, exist_ok=True)

    paths = sorted(glob.glob(os.path.join(a.folder, "*.pdf")))
    if not paths:
        print(f"no PDFs in {a.folder}")
        return 1
    rows, crashes = [], []
    for path in paths:
        name = short_name(path)
        with pdfplumber.open(path) as pdf:
            exp = expected_counts(pdf)
            pages, body, _, _ = P.analyse(pdf)
            p1 = [l for l in pages[0]["lines"] if l.kind != "header"]
            tsize = max(l.size() for l in p1)
            heads = sum(1 for pg in pages for l in pg["lines"] if l.kind == "heading"
                        and not (l.page == 0 and l.size() >= tsize - 0.5))
            merged = merged_lines(pages, body)
        try:
            with redirect_stdout(io.StringIO()):
                st = P.convert(path, os.path.join(a.out, name + ".epub"))
        except Exception as e:       # report and keep going with the other papers
            tb = traceback.extract_tb(e.__traceback__)[-1]
            crashes.append(f"{name}: {type(e).__name__}: {e} (pdf2xteink.py line {tb.lineno}: {tb.line})")
            st = {"chapters": "X", "figures": "X", "tables": "X", "equations": "X"}
        est = (max(exp["figure"], default=0), max(exp["table"], default=0))
        ef, et = CONFIRMED.get(name, est)
        if name in CONFIRMED and est != CONFIRMED[name]:
            crashes.append(f"{name}: caption-text estimate {est} differs from confirmed {CONFIRMED[name]}")
        rows.append((name, st["chapters"], heads, st["figures"], ef, st["tables"], et,
                     st["equations"], merged, exp))

    hdr = f"{'paper':<17}{'chap':>5}{'head':>6}{'fig':>5}{'exp':>5}{'tab':>5}{'exp':>5}{'eq':>5}{'merged':>8}"
    print(hdr)
    print("-" * len(hdr))
    for name, ch, hd, f, ef, t, et, eq, mg, _ in rows:
        print(f"{name:<17}{ch:>5}{hd:>6}{f:>5}{ef:>5}{t:>5}{et:>5}{eq:>5}{mg:>8}")
    for c in crashes:
        print("NOTE" if "estimate" in c else "CRASH", c)
    if a.expected:
        print()
        for r in rows:
            print(f"{r[0]}: figures {sorted(r[-1]['figure'])}  tables {sorted(r[-1]['table'])}")


if __name__ == "__main__":
    sys.exit(main())
