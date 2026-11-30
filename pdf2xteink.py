"""
pdf2xteink: convert a research-paper PDF into an EPUB that reads well on a
small e-ink reader (Xteink X4 Pro, 480 x 800 portrait).

What it does
  - Rebuilds the text as reflowable paragraphs in reading order, for one- and
    two-column papers (the column gutter is detected once per paper).
  - Splits the text into chapters at the paper's top-level section headings;
    subsections become headings inside the chapter.
  - Finds figures and tables from their captions ("Figure N", "Fig. N",
    "Table N") and gives each one its own chapter: a caption page, then the
    whole figure on one screen (rotated 90 degrees when it is wider than tall),
    then, with --figures panels (default), one screen per panel when the figure
    splits cleanly into 2-6 panels. Tables that are really prose or code
    listings are kept as text.
  - Crops display equations as images, so the math is not garbled by text
    extraction.
  - Maps math symbols that the PDF stores without a Unicode character using
    glyphs.json (next to this script); --label-glyphs helps add new ones.
  - Leaves a short "Figure N" link in the text where each figure was.

Usage
  pip install -r requirements.txt               # wordfreq and fonttools are optional
  python pdf2xteink.py paper.pdf                # writes paper.epub next to the PDF
  python pdf2xteink.py *.pdf --out-dir epubs/   # all EPUBs into one folder
  python pdf2xteink.py paper.pdf -o out.epub --figures simple --debug-dir debug/
  python pdf2xteink.py --label-glyphs paper.pdf # confirm unknown math symbols

Limits
  - Needs a text layer: scanned PDFs are not supported (no OCR).
  - One or two columns only.
  - Inline math in sentences is extracted as text, so it can look rough.
  - Figures and tables without a "Figure N" / "Table N" caption are not exported.
  - Layout analysis is heuristic and can get unusual journal styles wrong.
"""

import argparse
import html
import io
import json
import os
import re
import statistics
import sys
import traceback
import unicodedata
import uuid
import zipfile
from collections import Counter
from datetime import datetime, timezone

import numpy as np
import pdfplumber
from PIL import Image, ImageFilter, ImageOps

# ---------------------------------------------------------------- settings
SCREEN_W, SCREEN_H = 480, 800        # X4 Pro portrait, pixels
PT_PER_IN = 72
MATH_FONT_HINTS = ("CMMI", "CMSY", "CMEX", "CMR", "CMBX", "MSBM", "MSAM",
                   "CambriaMath", "Math", "Symbol", "STIX", "rsfs", "EUSM", "EUFM",
                   "MTMI", "MTSY", "MTEX")                     # MathTime (Medical Physics)
BOLD_HINTS = ("Bold", "Medi", "Semibold", "Black", "Heavy", "CMBX", "SFBX", "-B")
ITALIC_HINTS = ("Ital", "Oblique", "-It", "CMTI")
MONO_HINTS = ("Courier", "Mono", "CMTT", "SFTT", "Inconsolata", "Consolas", "Menlo", "LMTypewriter", "Typewriter")
# "Figure 3:", "Fig. 3.", "FIGURE 3.", "TABLE IV" (IEEE: number alone, title on the next line)
CAPTION_RE = re.compile(r"^(Figure|Fig\.?|Table|Tab\.)\s*(\d+|[IVX]+)(?:\s*[:.|]|\s*$)", re.I)
EQNUM_RE = re.compile(r"\((\d+[a-z]?)\)\s*$")
HEADING_NUM_RE = re.compile(r"^(\d+(?:\.\d+){0,3})\.?\s+\S")
ROMAN_HEAD_RE = re.compile(r"^[IVX]+\.\s+[A-Z][A-Z0-9 ,:;&()\-–—]+$")   # IEEE "III. EXPERIMENTAL RESULTS"
LETTER_HEAD_RE = re.compile(r"^[A-H]\.\s+[A-Z]")                                 # IEEE "B. Graph Construction"
SUBSEC_RE = re.compile(r"^[IVX]+\.[A-Z](\.\d+)?\.\s+\S")                          # Med. Phys. "II.A. Filtered ..."
REFS_HEAD_RE = re.compile(r"^(References|Bibliography|Literature Cited)$", re.I)
REF_START_RE = re.compile(r"^\[\d+\]\s")     # "[15] Z. Cao", not a wrapped "[15], [16]. Lotter"
NUM_REF_RE = re.compile(r"^\d{1,3}\.\s+\S")    # "12. Salomon A: ..." (only inside References)
# ---------------------------------------------------------------- glyphs without Unicode
# Glyphs without a Unicode mapping arrive as "(cid:N)". The code N is renumbered in
# every subset font, so they are identified by the glyph *name* in the embedded font's
# encoding and looked up in glyphs.json (see its _doc). Unknown glyphs become UNKNOWN.
GLYPHS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "glyphs.json")
UNKNOWN = "\ufffd"
FONT_GLYPH_NAMES = {}          # BaseFont -> {code: glyph name}, for the PDF being converted
GLYPH_USE = Counter()          # (font, glyph name or #code, char, status) -> uses, for --label-glyphs
_GLYPH_DB = None
SIZE_SUFFIX_RE = re.compile(r"(big|Big|bigg|Bigg|bt|ex|text|display|wide|wider|widest|\d)+$")

try:
    from fontTools import agl as _agl
except ImportError:            # optional: without it only glyphs.json names are known
    _agl = None


def glyph_db():
    global _GLYPH_DB
    if _GLYPH_DB is None:
        try:
            with open(GLYPHS_PATH, encoding="utf-8") as f:
                _GLYPH_DB = json.load(f)
        except FileNotFoundError:
            _GLYPH_DB = {"fonts": [], "names": {}, "codes": {}}
    return _GLYPH_DB


def load_font_glyph_names(pdf):
    """code -> glyph name for every simple font in the PDF (encoding Differences, or the
    font program's built-in encoding)."""
    from pdfminer.pdftypes import resolve1
    FONT_GLYPH_NAMES.clear()
    for p in pdf.pages:
        fonts = resolve1(p.page_obj.resources.get("Font", {})) if p.page_obj.resources else {}
        for ref in (fonts or {}).values():
            try:
                f = resolve1(ref)
                base = str(resolve1(f.get("BaseFont", ""))).strip("/'")
                if base in FONT_GLYPH_NAMES:
                    continue
                FONT_GLYPH_NAMES[base] = font_glyph_names(f, resolve1)
            except Exception:              # a damaged font dictionary: no names for it
                continue


def font_glyph_names(f, resolve1):
    names = {}
    enc = resolve1(f.get("Encoding"))
    if isinstance(enc, dict) and enc.get("Differences"):
        code = 0
        for d in resolve1(enc["Differences"]):
            if isinstance(d, int):
                code = d
            else:
                names[code] = str(d).strip("/'")
                code += 1
    if names:
        return names
    fd = resolve1(f.get("FontDescriptor") or {}) or {}
    if "FontFile" in fd:                   # Type 1: built-in encoding in the cleartext part
        stream = resolve1(fd["FontFile"])
        data = stream.get_data()
        clear = data[:int(resolve1(stream.get("Length1", len(data))))].decode("latin-1", "ignore")
        names = {int(c): n for c, n in re.findall(r"dup\s+(\d+)\s*/(\S+)\s+put", clear)}
    elif "FontFile3" in fd:                # CFF: built-in encoding (needs fontTools)
        try:
            from fontTools.cffLib import CFFFontSet
            cff = CFFFontSet()
            cff.decompile(io.BytesIO(resolve1(fd["FontFile3"]).get_data()), None)
            top = cff[cff.fontNames[0]]
            if isinstance(getattr(top, "Encoding", None), list):
                names = {i: n for i, n in enumerate(top.Encoding) if n != ".notdef"}
        except Exception:
            pass
    return names


def glyph_entry(fontname, code):
    """(char or None, status, key) for glyph `code` of font `fontname`."""
    db = glyph_db()
    short = short_font(fontname)
    name = FONT_GLYPH_NAMES.get(fontname, {}).get(code)
    if name:
        for fam in db["fonts"]:
            if any(m in short for m in fam["match"]) and name in fam["glyphs"]:
                e = fam["glyphs"][name]
                return e["char"], e["status"], name
        base = SIZE_SUFFIX_RE.sub("", name)
        for n in (name, base):
            if n in db["names"]:
                return db["names"][n]["char"], db["names"][n]["status"], name
        if _agl:
            for n in (name, base):
                u = _agl.toUnicode(n)
                if u and u != n and len(u) == 1:
                    return u, "standard", name
        return None, "unknown", name
    e = db["codes"].get(short, {}).get(str(code))
    if e:
        return e["char"], e["status"], f"#{code}"
    return None, "unknown", f"#{code}"


def unreliable_box(c):
    """Glyph whose box says little about where its ink is: unknown glyphs, and fonts marked
    place_by_baseline in glyphs.json (LaTeX's circle font draws bullets 6pt below its box)."""
    if not c["text"].startswith("(cid:"):
        return False
    if char_text(c) == UNKNOWN:
        return True
    short = short_font(c["fontname"])
    return any(fam.get("place_by_baseline") and any(m in short for m in fam["match"]) for fam in glyph_db()["fonts"])


def cid_text(t, fontname):
    """Text for a "(cid:N)" glyph: its mapping from glyphs.json, or UNKNOWN."""
    try:
        code = int(t[5:-1])
    except ValueError:
        return UNKNOWN
    ch, status, key = glyph_entry(fontname, code)
    GLYPH_USE[(short_font(fontname), key, ch or "", status)] += 1
    return ch or UNKNOWN
LIGATURES = {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi",
             "\ufb04": "ffl", "\ufb05": "st", "\ufb06": "st"}


def roman_to_int(s):
    vals = {"I": 1, "V": 5, "X": 10, "L": 50}
    total, prev = 0, 0
    for ch in reversed(s.upper()):
        v = vals[ch]
        total = total - v if v < prev else total + v
        prev = max(prev, v)
    return total


def caption_key(m):
    """(kind, number as str) from a CAPTION_RE match; Roman numerals become Arabic."""
    kind = "table" if m.group(1).lower().startswith("tab") else "figure"
    n = m.group(2)
    return kind, n if n.isdigit() else str(roman_to_int(n))


def page_chars(page):
    """The page's characters, without the degenerate ones (size below 1pt): some PDFs
    carry zero-size copies of figure labels that would otherwise join text lines."""
    return [c for c in page.chars if c["size"] >= 1.0]


def short_font(name):
    return name.split("+")[-1]


def is_math_font(name):
    n = short_font(name)
    return any(h in n for h in MATH_FONT_HINTS)


def is_bold(name):
    n = short_font(name)
    return any(h in n for h in BOLD_HINTS)


def is_italic(name):
    n = short_font(name)
    return any(h in n for h in ITALIC_HINTS)


def char_text(c):
    t = LIGATURES.get(c["text"], c["text"])
    return cid_text(t, c["fontname"]) if t.startswith("(cid:") else t


EDGE_NUM_RE = re.compile(r"\((\d{1,3}[a-z]?)\)$")


def edge_number(lines, right, min_gap=2.0):
    """Equation number "(n)" set at the column's right edge, possibly spread over
    neighbouring rows (tall parentheses of a fraction sit on another row than the
    digits). Returns (number, x of the opening parenthesis) or None. The number must
    be set off from the equation by a gap of more than min_gap font sizes (strict when
    deciding whether a line is an equation at all, loose for known equations)."""
    cs = sorted((c for l in lines for c in l.all_chars() if c["text"].strip()), key=lambda c: c["x0"])
    tail = [c for c in cs if c["x0"] > right - 35]
    m = EDGE_NUM_RE.search("".join(char_text(c) for c in tail))
    if not m:
        return None
    num_chars = tail[len(tail) - len(m.group(0)):]      # the characters of "(n)"
    x_open = num_chars[0]["x0"]
    rest = [c["x1"] for c in cs if c["x1"] <= x_open + 0.5 and all(c is not d for d in num_chars)]
    size = statistics.median(c["size"] for c in cs)
    if rest and x_open - max(rest) <= min_gap * size:
        return None
    return m.group(1), x_open


# accents that sit above a letter -> the combining character they become
ACCENT_COMBINING = {"ˆ": "̂", "^": "̂", "̂": "̂", "˜": "̃", "~": "̃",
                    "̃": "̃", "¯": "̄", "̄": "̄", "˙": "̇", "̇": "̇",
                    "¨": "̈", "̈": "̈", "ˇ": "̌", "˘": "̆", "´": "́",
                    "`": "̀", "⃗": "⃗", "→": "⃗"}
COMBINING_FALLBACK = {"̂": "ˆ", "̃": "˜", "̄": "¯", "̇": "˙", "̈": "¨",
                      "⃗": "→"}


def same_baseline(a, b):
    """Accent a can sit on letter b: TeX puts an accent on the letter's baseline, raised a
    little over tall letters (glyph boxes are unreliable for this; the text matrix isn't)."""
    if not (a.get("matrix") and b.get("matrix")):
        return True
    d = a["matrix"][5] - b["matrix"][5]       # > 0: the accent's baseline is higher
    return -1.5 <= d <= 4.0


def attach_accents(chars):
    """Accents placed over a letter (they overlap it horizontally, which ordinary text
    never does) attach to that letter. Returns {"on": {id(letter): [combining]},
    "drop": {id(accent)}}."""
    on, drop = {}, set()
    for a in chars:
        comb = ACCENT_COMBINING.get(char_text(a))
        if not comb:
            continue
        aw = max(a["x1"] - a["x0"], 0.1)
        best, best_ov = None, 0.0
        for b in chars:
            if b is a or not char_text(b).strip() or char_text(b) in ACCENT_COMBINING                     or not same_baseline(a, b):
                continue
            ov = min(a["x1"], b["x1"]) - max(a["x0"], b["x0"])
            if ov > best_ov:
                best, best_ov = b, ov
        if best is not None and best_ov >= 0.4 * min(aw, best["x1"] - best["x0"])                 and (comb != "⃗" or char_text(a) != "→" or a["size"] <= best["size"]):
            on.setdefault(id(best), []).append(comb)
            drop.add(id(a))
    return {"on": on, "drop": drop}


def font_family(name):
    """"Times-Roman" -> "Times", "NimbusRomNo9L-ReguItal" -> "NimbusRomNo9L"."""
    return re.split(r"[-,]", short_font(name))[0]


def is_small_cap(c, base_bottom):
    """A smaller capital sitting on the line's baseline (small caps: "INTRODUCTION"
    with only the "I" at full size), as opposed to a raised/lowered script."""
    return (c["text"].isupper() or c["text"] in "-&,:") and abs(c["bottom"] - base_bottom) < 0.8


# ---------------------------------------------------------------- lines
class Line:
    """One visual line of text: main-size chars plus attached sub/superscripts."""

    def __init__(self, chars, page_no):
        self.chars = chars
        self.page = page_no
        self.x0 = min(c["x0"] for c in chars)
        self.x1 = max(c["x1"] for c in chars)
        # an unknown glyph's box can be far off its ink: it doesn't set the line's height
        vert = [c for c in chars if not unreliable_box(c)] or chars
        self.top = min(c["top"] for c in vert)
        self.bottom = max(c["bottom"] for c in vert)
        self.kind = "other"          # body | heading | caption | math | header | other
        self.level = 0
        self.small = []              # attached small chars

    @property
    def text(self):
        return "".join(w["text"] for w in self.words()).strip()

    def all_chars(self):
        return sorted(self.chars + self.small, key=lambda c: c["x0"])

    def words(self, body_size=10.0):
        """Return list of dicts {text, bold, italic, script} with spaces as separate items."""
        out = []
        chars = self.all_chars()
        if not chars:
            return out
        # baseline estimated from main-size chars
        main = self.chars
        base_top = statistics.median(c["top"] for c in main)
        base_bot = statistics.median(c["bottom"] for c in main)
        mid = (base_top + base_bot) / 2
        marks = attach_accents(chars)
        known = [c for c in self.chars if not (c["text"].startswith("(cid:") and char_text(c) == UNKNOWN)]
        band = (min(c["top"] for c in known), max(c["bottom"] for c in known)) if known else (self.top, self.bottom)
        prev = None
        for c in chars:
            if id(c) in marks["drop"]:
                continue                     # an accent now combined with its letter
            t = LIGATURES.get(c["text"], c["text"])
            if t.startswith("(cid:"):
                t = cid_text(t, c["fontname"])
            if id(c) in marks["on"]:
                t = unicodedata.normalize("NFC", t + "".join(marks["on"][id(c)]))
            elif t in COMBINING_FALLBACK:
                t = COMBINING_FALLBACK[t]    # a combining accent with no letter under it
            if prev is not None:
                gap = c["x0"] - prev["x1"]
                if gap > 0.1 * max(prev["size"], c["size"]) + 0.2:
                    out.append({"text": " ", "bold": False, "italic": False, "script": ""})
            script = ""
            if (c in self.small or c["size"] < 0.85 * body_size) and not is_small_cap(c, base_bot):
                cmid = (c["top"] + c["bottom"]) / 2
                if cmid < mid - 1.0:
                    script = "sup"
                elif cmid > mid + 1.0:
                    script = "sub"
            out.append({"text": t, "bold": is_bold(c["fontname"]),
                        "italic": is_italic(c["fontname"]), "script": script, "x": c["x0"], "c": c,
                        "band": band})
            prev = c
        # stacked scripts (x_v^(i)) arrive interleaved by x; emit subscript run, then superscript run
        res, i = [], 0
        while i < len(out):
            if out[i]["script"]:
                j = i
                while j < len(out) and out[j]["script"]:
                    j += 1
                run = out[i:j]
                res += [w for w in run if w["script"] == "sub"] + [w for w in run if w["script"] == "sup"]
                i = j
            else:
                res.append(out[i])
                i += 1
        return res

    def max_word_gap(self):
        cs = self.all_chars()
        gaps = [b["x0"] - a["x1"] for a, b in zip(cs, cs[1:])]
        return max(gaps) if gaps else 0.0

    def math_fraction(self, body_family=None):
        """Share of characters in math fonts. The paper's own body font never counts
        (LaTeX papers set body text in CMR, which is also a math font)."""
        cs = self.all_chars()
        nonspace = [c for c in cs if c["text"].strip()]
        if not nonspace:
            return 0.0
        return sum(is_math_font(c["fontname"]) and font_family(c["fontname"]) != body_family
                   for c in nonspace) / len(nonspace)

    def sup_number(self):
        """Number of a reference entry that starts with a raised small number glued to
        the first author ("14P. Gilbert"), or None."""
        cs = [c for c in self.all_chars() if c["text"].strip()]
        if not cs:
            return None
        big = statistics.median(c["size"] for c in cs)
        i = 0
        while i < len(cs) and cs[i]["text"].isdigit() and cs[i]["size"] < 0.8 * big:
            i += 1
        if 0 < i < len(cs) and i <= 3 and cs[i]["text"].isupper() and cs[i]["x0"] - cs[i - 1]["x1"] < 1.0:
            return int("".join(c["text"] for c in cs[:i]))
        return None

    def set_off_number(self):
        """An equation number "(n)" at the column's right edge, after a wide gap."""
        return len(self.all_chars()) > 3 and edge_number([self], self.cr) is not None

    def plain_word_run(self, body_family=None):
        """Longest run of consecutive ordinary words (letters only, not in a math font):
        display equations have short runs ("for all i"), prose has long ones."""
        best = run = 0
        word, plain = "", True
        cs = self.all_chars() + [None]
        for a, b in zip(cs, cs[1:]):
            word += a["text"]
            plain = plain and not (is_math_font(a["fontname"]) and font_family(a["fontname"]) != body_family)
            if b is None or b["x0"] - a["x1"] > 0.1 * max(a["size"], b["size"]) + 0.2:
                if plain and re.fullmatch(r"[A-Za-z][a-z]+[-,.;:]?", word):
                    run += 1
                    best = max(best, run)
                else:
                    run = 0
                word, plain = "", True
        return best

    def bold_fraction(self):
        cs = [c for c in self.chars if c["text"].strip()]
        return sum(is_bold(c["fontname"]) for c in cs) / max(1, len(cs))

    def font_fraction(self, test):
        cs = [c for c in self.all_chars() if c["text"].strip()]
        return sum(bool(test(c["fontname"])) for c in cs) / max(1, len(cs))

    def size(self):
        return statistics.median(c["size"] for c in self.chars)


def find_gutter(pdf, body_size):
    """x position of the gap between two text columns, or None for one column.
    Looks for a band near the page centre that body-size text (summed over the
    whole paper) almost never covers."""
    w = int(float(pdf.pages[0].width))
    cov = np.zeros(w + 2)
    for p in pdf.pages:
        for c in page_chars(p):
            if abs(c["size"] - body_size) < 0.6 and c["text"].strip():
                cov[max(0, int(c["x0"])):min(w, int(c["x1"])) + 1] += 1
    if not cov.any():
        return None
    low = cov <= 0.12 * cov.max()
    best, run = None, None
    for x in range(int(0.35 * w), int(0.65 * w)):
        if low[x]:
            run = [x, x] if run is None else [run[0], x]
            if best is None or run[1] - run[0] > best[1] - best[0]:
                best = list(run)
        else:
            run = None
    if best is None or best[1] - best[0] < 4:
        return None
    return (best[0] + best[1]) / 2


def split_at_gutter(chars, gutter, body_size):
    """Cut a row of chars where a wide gap crosses the column gutter, so left- and
    right-column lines at the same height stay separate. Full-width lines (title,
    wide captions) have no wide gap at the gutter and stay whole."""
    if gutter is None or len(chars) < 2:
        return [chars]
    cs = sorted(chars, key=lambda c: c["x0"])
    parts, cur = [], [cs[0]]
    for a, b in zip(cs, cs[1:]):
        if b["x0"] - a["x1"] >= 0.6 * body_size and a["x1"] <= gutter + 3 and b["x0"] >= gutter - 3:
            parts.append(cur)
            cur = []
        cur.append(b)
    parts.append(cur)
    return parts


def side(x0, x1, gutter):
    """-1 left column, 1 right column, 0 spans both (or no gutter)."""
    if gutter is None:
        return 0
    if x1 <= gutter + 3:
        return -1
    if x0 >= gutter - 3:
        return 1
    return 0


def build_lines(page, page_no, body_size, gutter=None):
    """Group chars into visual lines; small chars attach to the nearest main line."""
    chars = [c for c in page_chars(page) if c.get("upright", True) and c["text"] != ""]
    big = [c for c in chars if c["size"] >= 0.88 * body_size]
    small = [c for c in chars if c["size"] < 0.88 * body_size]

    # cluster main chars by vertical centre
    def ccy(c):
        """Vertical centre used for grouping. An unknown glyph's box can be far from its
        ink (TeX's circle-font bullet sits 6pt high), so use its baseline instead."""
        if unreliable_box(c) and c.get("matrix"):
            return float(page.height) - c["matrix"][5] - 0.3 * c["size"]
        return (c["top"] + c["bottom"]) / 2
    unknown = unreliable_box
    big.sort(key=lambda c: ((c["top"] + c["bottom"]) / 2, c["x0"]))
    rows = []
    for c in (c for c in big if not unknown(c)):
        cy = (c["top"] + c["bottom"]) / 2
        for r in rows:
            if abs(r["cy"] - cy) <= 0.35 * c["size"]:
                r["chars"].append(c)
                r["cy"] = statistics.median((d["top"] + d["bottom"]) / 2 for d in r["chars"])
                break
        else:
            rows.append({"cy": cy, "chars": [c]})
    for c in (c for c in big if unknown(c)):     # join the nearest row without moving it
        k = side(c["x0"], c["x1"], gutter)
        best, bestd = None, 0.6 * c["size"]
        for r in rows:                              # rows still hold both columns: use this one's
            mine = [d for d in r["chars"] if side(d["x0"], d["x1"], gutter) in (k, 0)
                    and abs(d["x0"] - c["x1"]) < 3 * c["size"]]
            if mine:
                dist = abs(statistics.median((d["top"] + d["bottom"]) / 2 for d in mine) - ccy(c))
                if dist <= bestd:
                    best, bestd = r, dist
        if best:
            best["chars"].append(c)
        else:
            rows.append({"cy": ccy(c), "chars": [c]})
    lines = [Line(part, page_no) for r in rows for part in split_at_gutter(r["chars"], gutter, body_size)]

    # small chars: attach to a main line if they sit inside/next to it, else own lines
    orphan = []
    base_bot = {id(ln): statistics.median(c["bottom"] for c in ln.chars) for ln in lines}
    placed = []                      # (small char, line it joined) in x order
    for c in sorted(small, key=lambda c: c["x0"]):
        cy = (c["top"] + c["bottom"]) / 2
        cside = side(c["x0"], c["x1"], gutter)
        best, bestd = None, 1e9
        for ln in lines:
            lside = side(ln.x0, ln.x1, gutter)
            if lside and cside and lside != cside:
                continue          # never attach across the column gutter
            if ln.top - 4.5 <= cy <= ln.bottom + 4.5 and ln.x0 - 4 <= c["x0"] <= ln.x1 + 30:
                d = abs(cy - (ln.top + ln.bottom) / 2)
                if d < bestd:
                    best, bestd = ln, d
        # a script character touching the previous one on the same baseline ("L" then
        # its subscript "i" inside a fraction) joins the same line
        for d, dl in placed[-6:]:
            if dl is not None and abs((d["top"] + d["bottom"]) / 2 - cy) < 1.5 and -0.5 < c["x0"] - d["x1"] < 1.0                     and abs(d["bottom"] - c["bottom"]) < 2.5:
                best = dl
        placed.append((c, best if best is not None and best.size() >= 0.88 * body_size else None))
        if best is not None and best.size() >= 0.88 * body_size:
            best.small.append(c)
            if is_small_cap(c, base_bot[id(best)]):
                best.x1 = max(best.x1, c["x1"])     # a small-caps word continues the line
        else:
            orphan.append(c)
    # orphan small chars form their own lines (figure labels, tables, footnotes)
    orphan.sort(key=lambda c: ((c["top"] + c["bottom"]) / 2, c["x0"]))
    srows = []
    for c in orphan:
        cy = (c["top"] + c["bottom"]) / 2
        # of the rows at this height, join the one with characters nearest in x (a
        # small-caps "IG" belongs with its "F", not with the other column's line)
        near = [r for r in srows if abs(r["cy"] - cy) <= 0.4 * c["size"]]
        if near:
            r = min(near, key=lambda r: min(abs(d["x0"] - c["x0"]) for d in r["chars"]))
            r["chars"].append(c)
            r["cy"] += (cy - r["cy"]) / len(r["chars"])      # running mean, like the main rows
        else:
            srows.append({"cy": cy, "chars": [c]})
    lines += [Line(part, page_no) for r in srows for part in split_at_gutter(r["chars"], gutter, body_size)]
    # an accent whose letter ended up on another row (its own short row above the letter,
    # or a math-extension glyph whose box hangs a line lower than its ink) moves to the
    # line holding the letter it overlaps on the same baseline; attach_accents combines them
    def bases(a, cs):
        return [b for b in cs if b is not a and char_text(b).strip() and char_text(b) not in ACCENT_COMBINING
                and same_baseline(a, b)
                and min(a["x1"], b["x1"]) - max(a["x0"], b["x0"]) >= 0.4 * min(a["x1"] - a["x0"], b["x1"] - b["x0"])]
    for ln in list(lines):
        for a in [c for c in ln.chars + ln.small if char_text(c) in ACCENT_COMBINING]:
            if bases(a, ln.chars + ln.small):
                continue                     # its letter is on this line already
            acy = (a["top"] + a["bottom"]) / 2
            best, bestd = None, 1e9
            for m in lines:
                if m is ln or not m.chars:
                    continue
                mcy = (m.top + m.bottom) / 2
                if abs(mcy - acy) > 1.5 * m.size():
                    continue
                if bases(a, m.chars + m.small) and abs(mcy - acy) < bestd:
                    best, bestd = m, abs(mcy - acy)
            if best is not None:
                (ln.chars if a in ln.chars else ln.small).remove(a)
                best.small.append(a)
        if not ln.chars and ln.small:
            ln.chars, ln.small = ln.small, []
    lines = [l for l in lines if l.chars]
    for ln in lines:
        # an unknown glyph's box can be far off its ink: it doesn't stretch the line
        vert = [c for c in ln.chars + ln.small if not unknown(c)] or ln.chars + ln.small
        ln.top = min(c["top"] for c in vert)
        ln.bottom = max(c["bottom"] for c in vert)
        ln.x0 = min(c["x0"] for c in ln.chars + ln.small)
        ln.x1 = max(c["x1"] for c in ln.chars + ln.small)
    lines.sort(key=lambda l: (round(l.top), l.x0))
    return lines


# ---------------------------------------------------------------- analysis
def norm_header(t):
    return re.sub(r"\d+", "#", t.lower().replace(" ", ""))


def analyse(pdf):
    sizes = Counter()
    for p in pdf.pages:
        for c in page_chars(p):
            sizes[round(c["size"], 1)] += 1
    body_size = sizes.most_common(1)[0][0]
    load_font_glyph_names(pdf)               # (cid:N) glyphs are looked up by glyph name
    gutter = find_gutter(pdf, body_size)

    pages = []
    for i, p in enumerate(pdf.pages):
        pages.append({"page": p, "lines": build_lines(p, i, body_size, gutter),
                      "w": float(p.width), "h": float(p.height), "gutter": gutter})

    # text block margins from main-size, wide lines (per column when there are two)
    edges = {-1: ([], []), 0: ([], []), 1: ([], [])}
    min_w = (0.25 if gutter else 0.4) * pages[0]["w"]
    for pg in pages:
        for ln in pg["lines"]:
            if abs(ln.size() - body_size) < 0.6 and (ln.x1 - ln.x0) > min_w:
                s = side(ln.x0, ln.x1, gutter)
                edges[s][0].append(ln.x0)
                edges[s][1].append(ln.x1)

    def med(xs, default):
        return statistics.median(xs) if xs else default
    if gutter:
        left = med(edges[-1][0], 54.0)
        right = med(edges[1][1], pages[0]["w"] - 54)
        cols = {-1: (left, med(edges[-1][1], gutter - 6)), 1: (med(edges[1][0], gutter + 6), right),
                0: (left, right)}
    else:
        left = med(edges[0][0], 72.0)
        right = med(edges[0][1], pages[0]["w"] - 72)
        cols = {0: (left, right)}
    text_w = right - left
    for pg in pages:
        for ln in pg["lines"]:
            ln.cl, ln.cr = cols[side(ln.x0, ln.x1, gutter)]   # bounds of the line's column

    # running headers/footers: same text near top/bottom on many pages
    hdr = Counter()
    for pg in pages:
        for ln in pg["lines"]:
            if ln.top < 0.09 * pg["h"] or ln.bottom > 0.93 * pg["h"]:
                hdr[norm_header(ln.text)] += 1
    repeat = {k for k, v in hdr.items() if v >= max(3, 0.4 * len(pages))}
    for pg in pages:
        for ln in pg["lines"]:
            near_edge = ln.top < 0.09 * pg["h"] or ln.bottom > 0.93 * pg["h"]
            if near_edge and (norm_header(ln.text) in repeat or re.fullmatch(r"\d{1,3}", ln.text)):
                ln.kind = "header"

    fams = Counter(font_family(c["fontname"]) for p in pdf.pages[:3] for c in page_chars(p)
                   if abs(c["size"] - body_size) < 0.6 and c["text"].strip())
    body_family = fams.most_common(1)[0][0] if fams else ""

    def styled(ln):
        """Set apart from body text: italic, or a different font family (sans headings)."""
        return ln.font_fraction(is_italic) > 0.8 or \
            ln.font_fraction(lambda f: font_family(f) != body_family and not is_math_font(f)) > 0.8

    def after_refs(o):
        """True when line o comes after the References heading in reading order."""
        if refs_at is None:
            return False
        p, hs, htop = refs_at
        if o.page != p:
            return o.page > p
        k = side(o.x0, o.x1, pg["gutter"])
        return k > hs if (hs and k and k != hs) else o.top > htop

    # classify lines
    refs_at = None                       # (page, column side, top) of the References heading
    # journals without a References heading (Medical Physics): the list is a run of
    # entries numbered 1, 2, 3, ... with raised numbers glued to the first author
    if not any(REFS_HEAD_RE.match(ln.text) for pg in pages for ln in pg["lines"]):
        seq = sorted(((ln.page, side(ln.x0, ln.x1, gutter), ln.top, ln) for pg in pages for ln in pg["lines"]
                      if ln.kind != "header" and ln.sup_number() is not None), key=lambda t: t[:3])
        nums = [t[3].sup_number() for t in seq]
        for i, n in enumerate(nums):
            if n == 1 and nums[i + 1:i + 5] == [2, 3, 4, 5]:
                first = seq[i][3]
                first.refs_start = True
                refs_at = (first.page, seq[i][1], first.top - 1)
                break
    for pg in pages:
        for ln in pg["lines"]:
            ln.cont = []                 # continuation lines of a two-line heading
            if ln.kind == "header":
                continue
            s = ln.size()
            width = ln.x1 - ln.x0
            col_w = ln.cr - ln.cl
            t = ln.text
            indented = ln.x0 > ln.cl + 0.08 * col_w
            mf = ln.math_fraction(body_family)
            nchar = len(t.replace(" ", ""))
            if ((mf >= 0.45 and (indented or EQNUM_RE.search(t))) or (mf >= 0.85 and nchar >= 12) or
                    (EQNUM_RE.search(t) and indented and mf > 0.15) or ln.set_off_number()) and \
                    ln.plain_word_run(body_family) < 3:
                ln.kind = "math"
            elif CAPTION_RE.match(t) and 0.7 * body_size <= s < body_size + 1.0:
                ln.kind = "caption"          # captions are often set smaller than body text
            elif (s >= body_size - 0.5 and ln.bold_fraction() > 0.8 and len(t) < 90
                  and (HEADING_NUM_RE.match(t) or s > body_size + 1.2)):
                ln.kind = "heading"
                m = HEADING_NUM_RE.match(t)
                if m:                    # numbering decides depth: "2.1" is a subsection at any size
                    ln.level = min(3, m.group(1).count(".") + 1)
                elif s > body_size + 1.2:
                    ln.level = 1
                else:
                    ln.level = 2
            elif s >= 0.8 * body_size and REFS_HEAD_RE.match(t):
                ln.kind, ln.level = "heading", 1          # unnumbered "References" in any style
                if refs_at is None:
                    refs_at = (ln.page, side(ln.x0, ln.x1, pg["gutter"]), ln.top)
            elif (s >= body_size - 1.5 and len(t) < 90 and SUBSEC_RE.match(t)
                  and (ln.bold_fraction() > 0.6 or styled(ln))):
                ln.kind = "heading"                       # Med. Phys. "II.A." (and "II.A.1.")
                ln.level = 3 if SUBSEC_RE.match(t).group(1) else 2
            elif s >= body_size - 1.0 and len(t) < 90 and ROMAN_HEAD_RE.match(t):
                ln.kind, ln.level = "heading", 1          # IEEE section, small caps, not bold
            elif (s >= body_size - 1.0 and len(t) < 70 and LETTER_HEAD_RE.match(t)
                  and not re.search(r"[.:]\s*$", t) and ln.x1 < ln.cr - 0.1 * col_w and styled(ln)):
                ln.kind, ln.level = "heading", 2          # IEEE subsection, italic sans
            elif abs(s - body_size) < 0.8 and ln.max_word_gap() < 1.3 * body_size:
                ln.kind = "body" if width > 0.5 * col_w else "body?"
            else:
                ln.kind = "other"
        # short body-size lines count as body if they sit next to a full body line
        lines = pg["lines"]
        for i, ln in enumerate(lines):
            if ln.kind != "body?":
                continue
            near = [o for o in lines if o is not ln and o.kind == "body"
                    and (abs(o.top - ln.bottom) < 1.6 * body_size or abs(ln.top - o.bottom) < 1.6 * body_size)]
            ln.kind = "body" if near else "other"
        # running text set smaller than body (IEEE bold 9pt abstract): a block of
        # similar wide lines with normal word spacing reads as body text. Lines below
        # the last body line of their column are footnotes and stay "other".
        last_body = {}
        for o in lines:
            if o.kind == "body":
                k = side(o.x0, o.x1, pg["gutter"])
                last_body[k] = max(last_body.get(k, 0), o.bottom)

        def small_block(o):
            s = o.size()
            return (o.kind == "other" and 0.78 * body_size <= s <= body_size - 0.4
                    and o.max_word_gap() < 1.3 * s and (o.x1 - o.x0) > 0.5 * (o.cr - o.cl))
        cand = [o for o in lines if small_block(o)]
        for o in cand:
            k = side(o.x0, o.x1, pg["gutter"])
            floor = max(last_body.get(k, 0), last_body.get(0, 0))
            if o.top > floor and (k in last_body or o.top > 0.88 * pg["h"]) and not after_refs(o):
                continue                     # footnote: below the column's text, or low on the page
            if any(p is not o and abs(p.size() - o.size()) < 0.3 and side(p.x0, p.x1, pg["gutter"]) == k
                   and min(abs(p.top - o.bottom), abs(o.top - p.bottom)) < 1.2 * o.size() for p in cand):
                o.kind = "body"
        # two-line headings: a line right below a heading, in the same style, that the
        # heading runs into (long heading line or a trailing hyphen)
        for ln in lines:
            if ln.kind != "heading":
                continue
            last = ln
            for o in lines:
                if o is ln or o.kind not in ("other", "body", "body?", "heading") or \
                        side(o.x0, o.x1, pg["gutter"]) != side(ln.x0, ln.x1, pg["gutter"]):
                    continue
                if o.kind == "heading" and (HEADING_NUM_RE.match(o.text) or ROMAN_HEAD_RE.match(o.text)
                                            or LETTER_HEAD_RE.match(o.text)):
                    continue                 # the next heading, not a continuation
                # runs on: trailing hyphen, a line to the column edge, or an all-caps
                # section title continued in caps ("II. SYSTEM MODEL AND IMAGE" / "RECONSTRUCTION")
                runs_on = last.text.endswith("-") or last.x1 > ln.cr - 0.15 * (ln.cr - ln.cl) \
                    or bool(ROMAN_HEAD_RE.match(ln.text) and o.text.isupper())
                if (0 <= o.top - last.bottom < 0.5 * ln.size() and runs_on
                        and abs(o.size() - ln.size()) < 0.6
                        and abs(o.bold_fraction() - ln.bold_fraction()) < 0.2
                        and not HEADING_NUM_RE.match(o.text)):
                    o.kind = "headcont"
                    ln.cont.append(o)
                    last = o
        # equation numbers split across rows ("( )" on one row, "4" on the next, around
        # a fraction): the rows sharing the number are display math
        for ln in lines:
            if ln.kind in ("math", "header", "caption", "heading") or ln.x1 < ln.cr - 8:
                continue
            cy = (ln.top + ln.bottom) / 2
            k = side(ln.x0, ln.x1, pg["gutter"])
            rows = [o for o in lines if abs((o.top + o.bottom) / 2 - cy) < 9 and side(o.x0, o.x1, pg["gutter"]) == k
                    and o.kind not in ("header", "caption", "heading") and o.x1 > o.cr - 40]
            if len(rows) > 1 and edge_number(rows, ln.cr) and all(o.plain_word_run(body_family) < 3 for o in rows):
                for o in rows:
                    o.kind = "math"
        # front matter (title, authors, affiliation markers) holds no equations
        if pg is pages[0]:
            tsize = max((l.size() for l in lines if l.kind != "header"), default=body_size)
            starts = [l.top for l in lines if l.text.startswith("Abstract")
                      or (l.kind == "heading" and l.size() < tsize - 0.5)]
            fm_end = min(starts, default=0)
            for l in lines:
                if l.kind == "math" and l.bottom < fm_end:
                    l.kind = "other"
        # a caption starts its own block: a same-size text line just above it in the
        # same column means it is a wrapped body line ("... as shown in" / "Figure 8.")
        for ln in lines:
            if ln.kind != "caption":
                continue
            s = ln.size()
            for o in lines:
                if o is ln or o.kind not in ("body", "body?") or abs(o.size() - s) > 0.5:
                    continue
                if 0 <= ln.top - o.bottom < 0.5 * s and o.x0 < ln.x1 and ln.x0 < o.x1 \
                        and not re.search(r"[.:!?]\W*$", o.text):
                    ln.kind = "body"
                    break
    return pages, body_size, left, right


# ---------------------------------------------------------------- regions
def find_all_regions(pages, body_size, left, right):
    """find_regions for every page. Caption placement is consistent within a paper,
    so a dry run first collects the clear cases (running text on one side of the
    caption, figure/table content on the other); ambiguous captions then follow the
    majority for their kind."""
    saved = {id(l): l.kind for pg in pages for l in pg["lines"]}
    votes = []
    for pg in pages:
        find_regions(pg, body_size, left, right, votes=votes)
    for pg in pages:                         # undo the dry run
        for l in pg["lines"]:
            l.kind = saved[id(l)]
            if hasattr(l, "cap_side"):
                del l.cap_side
    prefer = {}
    for kind in ("figure", "table"):
        v = [above for k, above in votes if k == kind]
        if v:
            prefer[kind] = sum(v) * 2 >= len(v)
    for pg in pages:
        pg["regions"] = find_regions(pg, body_size, left, right, prefer=prefer)


def find_regions(pg, body_size, left, right, prefer=None, votes=None):
    """Figures/tables (from captions) and display equations on one page.
    prefer: {kind: True if above the caption} for ambiguous captions;
    votes: list to which clear (kind, above) decisions are appended."""
    lines = pg["lines"]
    regions = []
    used = set()
    flow = [l for l in lines if l.kind in ("body", "heading")]
    gutter = pg["gutter"]
    page = pg["page"]
    graphics = [o for o in page.images + page.rects + page.lines + page.curves
                if (o["bottom"] - o["top"]) < 0.8 * pg["h"]           # skip page frames
                and o["x0"] >= -2 and o["x1"] <= pg["w"] + 2]          # and clipped images

    def in_region(o):
        x0, top, x1, bottom = o
        return any(r["bbox"] and r["bbox"][0] - 2 <= x0 and x1 <= r["bbox"][2] + 2
                   and r["bbox"][1] - 2 <= top and bottom <= r["bbox"][3] + 2 for r in regions)

    def crosses_gutter(y0, y1, col_w):
        """Graphics or non-body text in this band that reach well into both columns
        (not counting anything already inside another figure/table)."""
        if gutter is None:
            return False
        objs = [(o["x0"], o["top"], o["x1"], o["bottom"]) for o in graphics]
        objs += [(l.x0, l.top, l.x1, l.bottom) for l in lines if l.kind in ("other", "body?", "math")]
        reach = 0.15 * col_w
        return any(x0 < gutter - reach and x1 > gutter + reach and bottom > y0 + 2 and top < y1 - 2
                   and not in_region((x0, top, x1, bottom)) for x0, top, x1, bottom in objs)

    def is_row(l):
        """A table row: two or more column-separating gaps (running text has none)."""
        cs = l.all_chars()
        return sum(1 for a, b in zip(cs, cs[1:]) if b["x0"] - a["x1"] > 0.8 * l.size()) >= 2

    def col_of(l):
        # caption lines belong to their caption's column (a garbled line may look wider)
        return getattr(l, "cap_side", None) if hasattr(l, "cap_side") else side(l.x0, l.x1, gutter)

    # caption blocks
    for i, ln in enumerate(lines):
        if ln.kind != "caption" or id(ln) in used:
            continue
        kind, num = caption_key(CAPTION_RE.match(ln.text))
        block = [ln]
        last = ln
        cap_size = ln.size()
        cap_side = side(ln.x0, ln.x1, pg["gutter"])
        for nxt in lines[i + 1:]:
            # continuation lines come from the caption's own column, or start at the
            # caption's left edge (a full-width caption's short last line)
            nside = side(nxt.x0, nxt.x1, pg["gutter"])
            if nside != cap_side and abs(nxt.x0 - ln.x0) >= 15:
                continue
            # similar size (IEEE small-caps titles are ~80% of the label), word-sized
            # gaps only (table header rows have wide gaps)
            if nxt.kind in ("body", "body?", "other") and nxt.top - last.bottom < 0.6 * cap_size \
                    and abs(nxt.size() - cap_size) <= 0.25 * cap_size \
                    and nxt.max_word_gap() < 1.3 * cap_size and id(nxt) not in used:
                block.append(nxt)
                last = nxt
            elif nxt.top > last.bottom + 0.6 * cap_size:
                break
        for b in block:
            b.kind = "caption"
            used.add(id(b))
        cap_top = min(b.top for b in block)
        cap_bot = max(b.bottom for b in block)
        for b in block:
            b.cap_side = cap_side
        hdr_bottom = max([l.bottom for l in lines if l.kind == "header" and l.top < pg["h"] / 2],
                         default=0.05 * pg["h"])
        # a horizontal rule right under the running header belongs to the header
        hdr_bottom = max([hdr_bottom] + [o["bottom"] for o in graphics
                                         if o["bottom"] - o["top"] < 2 and o["x1"] - o["x0"] > 0.8 * (right - left)
                                         and o["top"] < 0.12 * pg["h"] and o["top"] - hdr_bottom < 12])
        ftr_top = min([l.top for l in lines if l.kind == "header" and l.top > pg["h"] / 2],
                      default=0.95 * pg["h"])
        block_ids = {id(b) for b in block}

        def mine(l, s):
            return s == 0 or col_of(l) in (s, 0)

        def is_text(l):
            """Running text that bounds a figure/table: a heading, another caption, or
            a full-width body line (short body lines may be labels inside a figure)."""
            if id(l) in block_ids:
                return False
            return l.kind in ("heading", "caption") or                 (l.kind == "body" and (l.x1 - l.x0) > 0.8 * (l.cr - l.cl) and not is_row(l))

        def xspan(s):
            if s == 0:
                return left - 6, right + 6
            if s < 0:
                return ln.cl - 6, min(ln.cr + 6, gutter - 1)
            return max(ln.cl - 6, gutter + 1), ln.cr + 6

        def other_boxes(s):
            x0, x1 = xspan(s)
            return [r["bbox"] for r in regions if r["bbox"] and r["bbox"][0] < x1 and r["bbox"][2] > x0]

        def bound_above(s):
            texts = [l for l in lines if mine(l, s) and is_text(l) and l.bottom < cap_top - 1]
            y = max([l.bottom for l in texts] + [b[3] for b in other_boxes(s) if b[3] < cap_top]
                    + [hdr_bottom])
            # include the rest of that paragraph (a short last line is still text)
            for l in sorted((l for l in flow if mine(l, s) and l.top > y and l.bottom < cap_top - 1),
                            key=lambda l: l.top):
                if l.kind == "body" and l.top - y < 0.7 * l.size():
                    y = l.bottom
                else:
                    break
            return y + 2

        def bound_below(s):
            texts = [l.top for l in lines if mine(l, s) and is_text(l) and l.top > cap_bot + 1]
            return min(texts + [b[1] for b in other_boxes(s) if b[1] > cap_bot] + [ftr_top]) - 2

        def nearest(s, above):
            """Kind of the nearest thing above/below the caption in its column:
            'text' (running text), 'content' (graphics or figure/table text) or None."""
            x0, x1 = xspan(s)
            best, what = 1e9, None
            for l in lines:
                if id(l) in block_ids or l.kind == "header" or not mine(l, s):
                    continue
                d = cap_top - l.bottom if above else l.top - cap_bot
                if 0 <= d < best:
                    text = l.kind in ("heading", "caption") or (l.kind == "body" and not is_row(l))
                    best, what = d, ("text" if text else "content")
            for o in graphics:
                if o["x1"] < x0 or o["x0"] > x1:
                    continue
                d = cap_top - o["bottom"] if above else o["top"] - cap_bot
                if -1 <= d < best:
                    best, what = max(d, 0), "content"
            return what, best

        def frame(s, above):
            """A drawn frame (box around a listing or prompt) starting right at the
            caption: the content is everything inside it, prose-like or not."""
            x0, x1 = xspan(s)
            for o in graphics:
                w, h = o["x1"] - o["x0"], o["bottom"] - o["top"]
                if w < 0.5 * (x1 - x0) or h < 3 * cap_size or o["x0"] < x0 - 6 or o["x1"] > x1 + 6:
                    continue
                gap = cap_top - o["bottom"] if above else o["top"] - cap_bot
                if -1 <= gap < 1.5 * cap_size:
                    return o
            return None

        def box(s, above):
            x0, x1 = xspan(s)
            f = frame(s, above)
            if above:
                y0, y1 = min(bound_above(s), f["top"] - 1) if f else bound_above(s), cap_top - 1
            else:
                y0, y1 = cap_bot + 1, max(bound_below(s), f["bottom"] + 1) if f else bound_below(s)
            # an image that starts inside the box and runs well past its far edge belongs
            # to the next figure (Logullo: a photo starting just under a table)
            for o in page.images:
                if o["x1"] < x0 or o["x0"] > x1 or o["top"] < 0 or o["bottom"] > pg["h"] \
                        or o["x0"] < -2 or o["x1"] > pg["w"] + 2:
                    continue                         # clipped images have unreliable boxes
                if not above and y0 < o["top"] < y1 and o["bottom"] > y1 + 10:
                    y1 = o["top"] - 1
                if above and y0 < o["bottom"] < y1 and o["top"] < y0 - 10:
                    y0 = o["bottom"] + 1
            return x0, y0, x1, y1

        # figures normally sit above their caption and tables below, but styles differ
        # (CVPR puts table captions underneath): go the other way when running text
        # touches the caption on the usual side and figure/table content on the other
        s = cap_side
        above = kind == "figure"
        (usual, d_usual), (other, d_other) = nearest(s, above), nearest(s, not above)
        if other == "content" and usual == "text":
            above = not above                # clear case
            if votes is not None:
                votes.append((kind, above))
        elif usual == "content" and other == "text":
            if votes is not None:
                votes.append((kind, above))
        elif prefer and kind in prefer:
            above = prefer[kind]
        elif other == "content" and usual == "content" and d_other < d_usual:
            above = not above
        bbox = box(s, above)
        col_w = (ln.cr - ln.cl) if s else (right - left) / 2
        if s != 0 and crosses_gutter(bbox[1], bbox[3], col_w):
            s = 0                      # one-column caption under a full-width figure/table
            bbox = box(0, above)
        region = {"kind": kind, "num": num, "caption_lines": block, "bbox": bbox,
                  "anchor_y": cap_top, "page": pg["page"].page_number - 1}
        y0, y1 = bbox[1], bbox[3]
        if y1 - y0 > 12:
            regions.append(region)
        else:
            region["bbox"] = None
            regions.append(region)

    # anything inside a figure/table box belongs to that box, not the text
    def inside(l):
        for r in regions:
            if r["bbox"] is None:
                continue
            x0, y0, x1, y1 = r["bbox"]
            cy, cx = (l.top + l.bottom) / 2, (l.x0 + l.x1) / 2
            if y0 - 1 <= cy <= y1 + 1 and x0 - 1 <= cx <= x1 + 1:
                return True
        return False
    for l in lines:
        if l.kind in ("math", "other", "body", "body?") and inside(l):
            l.kind = "infig"

    # tables whose content is prose or a code listing are kept as text, not cropped
    for r in regions:
        if r["kind"] != "table" or r["bbox"] is None:
            continue
        x0, y0, x1, y1 = r["bbox"]
        content = [l for l in lines if l.kind == "infig" and y0 - 1 <= (l.top + l.bottom) / 2 <= y1 + 1
                   and x0 - 1 <= (l.x0 + l.x1) / 2 <= x1 + 1]
        r["text_lines"] = None
        if len(content) < 3:
            continue
        wide = sum(1 for l in content if l.max_word_gap() > 1.5 * l.size())
        mono = sum(1 for l in content if l.font_fraction(lambda f: any(h in f for h in MONO_HINTS)) > 0.5)
        prose = sum(1 for l in content if l.plain_word_run() >= 3)
        if wide <= 0.1 * len(content) and (mono > 0.5 * len(content) or prose > 0.4 * len(content)):
            r["text_lines"] = content
            r["code"] = mono > 0.5 * len(content)

    # display equations: group consecutive math lines
    math_lines = sorted([l for l in lines if l.kind == "math"], key=lambda l: l.top)
    groups = []
    for ln in math_lines:                    # consecutive lines, within one column
        k = side(ln.x0, ln.x1, gutter)
        near = [g for g in groups if g[0] == k and ln.top - g[1][-1].bottom < 0.9 * body_size]
        if near:
            near[-1][1].append(ln)
        else:
            groups.append((k, [ln]))
    for _, g in groups:
        text = "".join(l.text for l in g).replace(" ", "")
        if len(text) < 4 or not re.search(r"[A-Za-z=+<>−∑∫∂∈≤≥]", text):
            for l in g:                      # a stray symbol or affiliation markers, not an equation
                l.kind = "other"
            continue
        y0 = min(l.top for l in g)
        y1 = max(l.bottom for l in g)
        # absorb small orphan lines inside/adjacent to the equation band
        gx0, gx1 = min(l.x0 for l in g), max(l.x1 for l in g)
        changed = True
        while changed:
            changed = False
            for l in lines:
                if any(l is o for o in g) or l.kind not in ("other", "body?", "body") \
                        or l.x0 < gx0 - 20 or l.x1 > gx1 + 20:
                    continue
                if l.kind in ("other", "body?"):
                    near = l.top >= y0 - 0.8 * body_size and l.bottom <= y1 + 0.8 * body_size
                else:                       # a body-size formula row stacked on the equation
                    near = (l.top < y1 + 0.3 * body_size and l.bottom > y0 - 0.3 * body_size
                            and l.plain_word_run() < 2 and (l.x1 - l.x0) < 0.8 * (l.cr - l.cl)
                            and not re.search(r"[.:;]\W*$", l.text))
                if near and side(l.x0, l.x1, gutter) in (side(gx0, gx1, gutter), 0):
                    l.kind = "math"
                    g.append(l)
                    y0, y1 = min(y0, l.top), max(y1, l.bottom)
                    changed = True
        num = None
        x1 = max(l.x1 for l in g)
        en = edge_number(g, max(l.cr for l in g), min_gap=0.5)
        if en:
            num = en[0]
            # crop before the equation number
            x1 = max([c["x1"] for l in g for c in l.all_chars() if c["x1"] < en[1] - 1]
                     + [min(l.x0 for l in g) + 5])
        x0 = min(l.x0 for l in g)
        blank = [(l.x0, l.top, l.x1, l.bottom) for l in lines
                 if l.kind in ("body", "heading", "caption") and l.bottom > y0 - 4 and l.top < y1 + 4]
        regions.append({"kind": "equation", "num": num, "bbox": (x0 - 3, y0 - 2, x1 + 3, y1 + 2),
                        "blank": blank,
                        "anchor_y": y0, "page": pg["page"].page_number - 1,
                        "text": " ".join(l.text for l in g)})
    return regions


# ---------------------------------------------------------------- images
def render_crop(page, bbox, px_per_pt, blank=()):
    x0, y0, x1, y1 = bbox
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(float(page.width), x1), min(float(page.height), y1)
    img = page.crop((x0, y0, x1, y1)).to_image(resolution=px_per_pt * PT_PER_IN).original
    img = img.convert("L")
    if blank:
        from PIL import ImageDraw
        d = ImageDraw.Draw(img)
        for bx0, by0, bx1, by1 in blank:   # paint over neighbouring text lines
            d.rectangle([(bx0 - x0 - 1) * px_per_pt, (by0 - y0 - 0.5) * px_per_pt,
                         (bx1 - x0 + 1) * px_per_pt, (by1 - y0 + 0.5) * px_per_pt], fill=255)
    return img


def trim_white(img, pad=6, thresh=245):
    a = np.asarray(img)
    mask = a < thresh
    if not mask.any():
        return img
    ys, xs = np.where(mask)
    y0, y1 = max(0, ys.min() - pad), min(a.shape[0], ys.max() + pad + 1)
    x0, x1 = max(0, xs.min() - pad), min(a.shape[1], xs.max() + pad + 1)
    return img.crop((x0, y0, x1, y1))


def eink(img, gamma=1.35, sharpen=True):
    """Grayscale, stretch contrast, darken midtones so thin lines survive e-ink."""
    img = ImageOps.autocontrast(img, cutoff=0.5)
    lut = [round(255 * (v / 255) ** gamma) for v in range(256)]
    img = img.point(lut)
    if sharpen:
        img = img.filter(ImageFilter.UnsharpMask(radius=1.2, percent=70, threshold=2))
    return img


def fit(img, w, h):
    s = min(w / img.width, h / img.height, 1.0)
    if s < 1.0:
        img = img.resize((max(1, round(img.width * s)), max(1, round(img.height * s))), Image.LANCZOS)
    return img


INK = 240                # gray level below which a pixel counts as ink (gutters are whiter)


def ink_box(img, thresh=INK):
    """Bounding box (x0, y0, x1, y1) of the ink in a grayscale image, or None."""
    a = np.asarray(img) < thresh
    if not a.any():
        return None
    ys, xs = np.where(a)
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


def screen_image(page, bbox_pt, clip=None):
    """Render a PDF box for one 480x800 screen: rotated when wider than tall, rendered
    at the resolution that fills the screen (with 1.5x oversampling), trimmed, e-ink
    contrast. Returns (image, rotated)."""
    w, h = bbox_pt[2] - bbox_pt[0], bbox_pt[3] - bbox_pt[1]
    rotated = w > h
    fill = min(SCREEN_W / h, SCREEN_H / w) if rotated else min(SCREEN_W / w, SCREEN_H / h)
    pad = (bbox_pt[0] - 2, bbox_pt[1] - 2, bbox_pt[2] + 2, bbox_pt[3] + 2)
    if clip:                                   # never pad past the region's own box
        pad = (max(pad[0], clip[0]), max(pad[1], clip[1]), min(pad[2], clip[2]), min(pad[3], clip[3]))
    img = render_crop(page, pad, min(max(1.5 * fill, 2.0), 12.0))
    img = eink(trim_white(img))
    if rotated:
        img = img.rotate(90, expand=True)       # reader turns the device clockwise
    return fit(img, SCREEN_W, SCREEN_H), rotated


def page_image_html(src, label, rotated):
    note = f"{esc(label)}" + (" (rotated: turn the reader clockwise)" if rotated else "")
    return (f"<p class='pb note'>{note}</p>"
            f"<div class='img'><img src='{src}' alt='{esc(label)}'/></div>")


def xy_panels(img, min_frac=0.15, max_panels=6):
    """Split a figure into panels with a recursive XY-cut on white gutters.
    Returns panel boxes in reading order (pixels of img), or None unless the result
    is 2..max_panels clean panels each covering at least min_frac of the figure.
    Thin strips (sub-labels like "(a) ...", axis titles) are merged into the
    neighbouring panel before counting."""
    ink = np.asarray(img) < INK
    total = ink.shape[0] * ink.shape[1]

    def tight(b):
        x0, y0, x1, y1 = b
        sub = ink[y0:y1, x0:x1]
        if not sub.any():
            return None
        ys, xs = np.where(sub)
        return x0 + int(xs.min()), y0 + int(ys.min()), x0 + int(xs.max()) + 1, y0 + int(ys.max()) + 1

    def area(b):
        return (b[2] - b[0]) * (b[3] - b[1])

    def cut(b):
        """Parts of box b along the axis with the widest white gutter, or None."""
        best = None
        for axis in (0, 1):                     # 0: cut between rows, 1: between columns
            x0, y0, x1, y1 = b
            prof = ink[y0:y1, x0:x1].any(axis=1 - axis)
            n = len(prof)
            min_gap = max(3, int(0.01 * n))
            segs, gaps, start, i = [], [], 0, 0
            while i < n:
                if not prof[i]:
                    j = i
                    while j < n and not prof[j]:
                        j += 1
                    if i > 0 and j < n and j - i >= min_gap:
                        segs.append((start, i))
                        gaps.append(j - i)
                        start = j
                    i = j
                else:
                    i += 1
            segs.append((start, n))
            if len(segs) < 2:
                continue
            # merge thin strips into the neighbour across the narrower gutter
            while len(segs) > 1:
                k = min(range(len(segs)), key=lambda k: segs[k][1] - segs[k][0])
                if segs[k][1] - segs[k][0] >= 0.12 * n:
                    break
                if k == 0 or (k < len(segs) - 1 and gaps[k] < gaps[k - 1]):
                    segs[k:k + 2] = [(segs[k][0], segs[k + 1][1])]
                    del gaps[k]
                else:
                    segs[k - 1:k + 1] = [(segs[k - 1][0], segs[k][1])]
                    del gaps[k - 1]
            if len(segs) < 2:
                continue
            boxes = [tight((x0, y0 + s, x1, y0 + e) if axis == 0 else (x0 + s, y0, x0 + e, y1)) for s, e in segs]
            boxes = [q for q in boxes if q]
            if len(boxes) >= 2 and (best is None or max(gaps) > best[0]):
                best = (max(gaps), boxes)
        return best[1] if best else None

    def leaves(b, depth=0):
        parts = cut(b) if depth < 4 else None
        if not parts:
            return [b]
        return [q for p in parts for q in leaves(p, depth + 1)]

    def grid_order(boxes):
        """Boxes in reading order if they form a regular rows x columns grid (one box
        per cell, rows and columns aligned), else None."""
        def clusters(vals, tol):
            groups = []
            for v in sorted(vals):
                if groups and v - groups[-1][-1] <= tol:
                    groups[-1].append(v)
                else:
                    groups.append([v])
            return [sum(g) / len(g) for g in groups]
        H, W = ink.shape
        cy = [(q[1] + q[3]) / 2 for q in boxes]
        cx = [(q[0] + q[2]) / 2 for q in boxes]
        rows, cols = clusters(cy, 0.15 * H), clusters(cx, 0.15 * W)
        if len(rows) * len(cols) != len(boxes) or len(rows) < 2 or len(cols) < 2:
            return None
        cell = {}
        for q, y, x in zip(boxes, cy, cx):
            k = (min(range(len(rows)), key=lambda i: abs(rows[i] - y)), min(range(len(cols)), key=lambda j: abs(cols[j] - x)))
            if k in cell:
                return None
            cell[k] = q
        return [cell[k] for k in sorted(cell)]

    panels = [tight((0, 0, ink.shape[1], ink.shape[0]))]
    if panels[0] is None:
        return None
    # a regular grid of small panels (3x2 photos, each under min_frac) is still clean
    grid = None
    found = leaves(panels[0])
    if 4 <= len(found) <= max_panels and all(area(q) >= 0.05 * total for q in found):
        grid = grid_order(found)
    changed = True
    while changed:                              # refine while the result stays clean
        changed = False
        for idx in sorted(range(len(panels)), key=lambda i: -area(panels[i])):
            parts = cut(panels[idx])
            if not parts:
                continue
            trial = panels[:idx] + parts + panels[idx + 1:]
            if len(trial) <= max_panels and all(area(q) >= min_frac * total for q in trial):
                panels, changed = trial, True
                break
    if grid and len(grid) > len(panels):
        panels = grid
    return panels if len(panels) >= 2 else None


def save_panel_debug(img, panels, path):
    """Debug picture: the figure with its panel boxes numbered."""
    from PIL import ImageDraw
    os.makedirs(os.path.dirname(path), exist_ok=True)
    rgb = img.convert("RGB")
    d = ImageDraw.Draw(rgb)
    for i, (x0, y0, x1, y1) in enumerate(panels, 1):
        d.rectangle([x0, y0, x1 - 1, y1 - 1], outline=(220, 0, 0), width=3)
        d.rectangle([x0, y0, x0 + 22, y0 + 18], fill=(220, 0, 0))
        d.text((x0 + 6, y0 + 3), str(i), fill=(255, 255, 255))
    rgb.save(path)


def text_table_html(lines, code, body_size):
    """A listing/prompt "table" as text: code keeps its lines and indentation, prose
    is joined into paragraphs (break after a short line, at "(n)" items, or a gap)."""
    lines = sorted(lines, key=lambda l: l.top)
    left = min(l.x0 for l in lines)
    right = max(l.x1 for l in lines)
    if code:
        rows = [" " * max(0, round((l.x0 - left) / (0.5 * l.size()))) + l.text for l in lines]
        return "<pre class='code'>" + esc("\n".join(rows)) + "</pre>"
    paras, cur, prev = [], [], None
    for l in lines:
        if prev is not None and (prev.x1 < right - 0.15 * (right - left) or re.match(r"^\(\d+\)", l.text)
                                 or l.top - prev.bottom > 0.6 * l.size()):
            paras.append(cur)
            cur = []
        cur.append(l)
        prev = l
    paras.append(cur)
    return "\n".join(f"<p class='listing'>{join_lines_html(p, body_size)}</p>" for p in paras if p)


def to_jpeg(img):
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88, optimize=True, progressive=False)
    return buf.getvalue()


def dither4(img):
    """Optional: 4-level gray with Floyd-Steinberg dithering, like e-ink wallpapers."""
    pal = Image.new("P", (1, 1))
    pal.putpalette([0, 0, 0, 85, 85, 85, 170, 170, 170, 255, 255, 255] + [0, 0, 0] * 252)
    return img.convert("RGB").quantize(palette=pal, dither=Image.FLOYDSTEINBERG).convert("L")


# ---------------------------------------------------------------- text -> html
def esc(s):
    return html.escape(s, quote=False)


INLINE_IMAGE = None      # set by convert(): chars, alt -> <img> html for a token with an unknown glyph


def inline_unknown(words):
    """Replace each space-separated token that still contains an unknown glyph by an
    inline image of that token (when convert() provides INLINE_IMAGE), else show '?'."""
    out, tok = [], []

    def close():
        if tok and any(UNKNOWN in w["text"] for w in tok):
            alt = "".join(w["text"] for w in tok).replace(UNKNOWN, "?")
            chars = [w["c"] for w in tok if "c" in w]
            band = next((w["band"] for w in tok if "band" in w), None)
            raw = INLINE_IMAGE(chars, alt, band) if (INLINE_IMAGE and chars) else None
            if raw:
                out.append({"text": "", "raw": raw, "bold": False, "italic": False, "script": ""})
            else:
                out.extend(dict(w, text=w["text"].replace(UNKNOWN, "?")) for w in tok)
        else:
            out.extend(tok)
        tok.clear()
    for w in words:
        if w["text"] == " ":
            close()
            out.append(w)
        else:
            tok.append(w)
    close()
    return out


def words_to_html(words):
    out, cur, curfmt = [], [], None
    for w in inline_unknown(words):
        if "raw" in w:                       # an inline image: emitted as is
            if cur:
                out.append((curfmt, "".join(cur)))
                cur = []
            out.append(("raw", w["raw"]))
            curfmt = None
            continue
        fmt = (w["bold"], w["italic"] and not w["bold"], w["script"]) if w["text"] != " " else curfmt
        if fmt != curfmt and cur:
            out.append((curfmt, "".join(cur)))
            cur = []
        curfmt = fmt
        cur.append(w["text"])
    if cur:
        out.append((curfmt, "".join(cur)))
    res = []
    for fmt, t in out:
        if fmt == "raw":
            res.append(t)
            continue
        s = esc(t)
        if fmt is None:
            res.append(s)
            continue
        b, i, sc = fmt
        lead = s[:len(s) - len(s.lstrip())]
        trail = s[len(s.rstrip()):]
        s = s.strip()
        if not s:
            res.append(lead + trail)
            continue
        if sc:
            s = f"<{sc}>{s}</{sc}>"
        if i:
            s = f"<i>{s}</i>"
        if b:
            s = f"<b>{s}</b>"
        res.append(lead + s + trail)
    return "".join(res)


try:
    from wordfreq import zipf_frequency
except ImportError:              # optional: without it only the paper's own words are used
    zipf_frequency = None

VOCAB = set()          # words seen unhyphenated in this paper (filled by build_vocab)
HYPHENATED = set()     # words seen with an internal hyphen mid-line, e.g. "multi-task"
HYPH_END = re.compile(r"([A-Za-z]+)[-‐‑­]((?:</[a-z]+>)*)$")
WORD_START = re.compile(r"^((?:<[a-z]+>)*)([A-Za-z0-9]+)")


def build_vocab(pages):
    VOCAB.clear()
    HYPHENATED.clear()
    for pg in pages:
        for ln in pg["lines"]:
            t = re.sub(r"[-‐‑­]\s*$", "", ln.text)       # drop the line-end fragment's hyphen
            words = t.split()
            for i, w in enumerate(words):
                for h in re.findall(r"[A-Za-z]+[-‐‑][A-Za-z]+", w):
                    HYPHENATED.add(re.sub(r"[‐‑]", "-", h.lower()))
                if 0 < i < len(words) - 1:      # first/last words may be line-break fragments
                    VOCAB.update(x.lower() for x in re.findall(r"[A-Za-z]+", w) if "-" not in w)


def is_word(w):
    return zipf_frequency is not None and zipf_frequency(w, "en") >= 1.0


def join_hyphen(left, right):
    """Decide a line-end hyphen: True = it only splits a word (remove it),
    False = it is a real hyphen (keep it)."""
    if right[0].isdigit():
        return False                          # ResNet-101
    joined, hyph = (left + right).lower(), f"{left}-{right}".lower()
    if hyph in HYPHENATED:
        return False                          # the paper writes "multi-task" elsewhere
    if joined in VOCAB:
        return True                           # the paper writes "GNNexplainer", "PASCAL" elsewhere
    if right[0].isupper() or any(c.isupper() for c in left[1:]):
        return False                          # R-CNN, EfficientNet-B0
    if is_word(joined):
        return True                           # convolu-tional, classi-fication
    if zipf_frequency is None:
        return False
    # unknown joined word: a fragment that is not a word means a split word
    # (microcalci-fications); two real words means a compound (pre-trained)
    return not (is_word(left.lower()) and is_word(right.lower()))


def join_lines_html(lines, body_size):
    """Join line HTML fragments. A line-end hyphen is removed when it only splits a
    word; a real hyphen is kept and the lines are joined without a space."""
    parts = []
    for ln in lines:
        h = words_to_html(ln.words(body_size)).strip()
        if parts:
            prev = parts[-1]
            m = HYPH_END.search(prev)
            n = WORD_START.match(h)
            if m and n:
                in_compound = re.search(r"[-‐‑]$", prev[:m.start()])   # state-of- / the-art
                if not in_compound and join_hyphen(m.group(1), n.group(2)):
                    parts[-1] = prev[:m.start()] + m.group(1) + m.group(2)
                else:
                    parts[-1] = prev[:m.start()] + m.group(1) + "-" + m.group(2)
                parts.append(h)
                continue
            parts.append(" ")
        parts.append(h)
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def mark_front_notes(pg, body_size):
    """Page-1 footnotes (received dates, affiliations, correspondence, licence) become
    kind "note": per column, the run of smaller lines at the bottom, set apart from
    the text above by a size change or a gap. Full-width small lines count only in
    the bottom 15% of the page."""
    gutter, h = pg["gutter"], pg["h"]
    for k in ((-1, 1, 0) if gutter else (0,)):
        col = sorted((l for l in pg["lines"] if side(l.x0, l.x1, gutter) == k and l.kind != "header"),
                     key=lambda l: l.top)
        run = []
        for l in reversed(col):
            small = l.kind in ("body", "body?", "other") and l.size() < 0.95 * body_size
            if gutter and k == 0 and l.top < 0.85 * h:
                small = False
            if small and (not run or (abs(l.size() - run[-1].size()) < 0.3
                                      and run[-1].top - l.bottom < 2.5 * l.size())):
                run.append(l)
            else:
                above = l
                break
        else:
            above = None
        if not run or run[-1].top < 0.4 * h:
            continue
        top = run[-1]
        if above is None or abs(above.size() - top.size()) >= 0.4 or top.top - above.bottom >= 0.8 * top.size():
            for l in run:
                l.kind = "note"


def group_notes(lines, body_size):
    """Join note lines into paragraphs: a new note starts on an indented line, after a
    short line, after a gap, in another column, or at a footnote marker."""
    out, cur, prev = [], [], None
    for l in lines:
        left_edge = min(o.x0 for o in lines if side(o.x0, o.x1, None) == 0 and o.cl == l.cl)
        new = prev is None or prev.cl != l.cl or l.x0 > left_edge + 3 \
            or prev.x1 < prev.cr - 0.15 * (prev.cr - prev.cl) or l.top - prev.bottom > 0.6 * l.size() \
            or l.text[:1] in "*∗†‡§¶"
        if new and cur:
            out.append(join_lines_html(cur, body_size))
            cur = []
        cur.append(l)
        prev = l
    if cur:
        out.append(join_lines_html(cur, body_size))
    return out


def link_refs(html_text, known):
    def link(kind):
        def sub(m):
            n = m.group(2)
            key = (kind, n if n.isdigit() else str(roman_to_int(n)))
            if key in known:
                return f'<a href="{known[key]}">{m.group(0)}</a>'
            return m.group(0)
        return sub
    html_text = re.sub(r"\b(Fig\.|Figure|Figs\.|FIGURE)\s?(\d+)", link("figure"), html_text)
    html_text = re.sub(r"\b(Tables?|Tab\.|TABLE)\s?(\d+|[IVX]+\b)", link("table"), html_text)
    return html_text


# ---------------------------------------------------------------- main build
def convert(pdf_path, out_path, dither=False, debug_dir=None, figures="panels"):
    pdf = pdfplumber.open(pdf_path)
    pages, body_size, left, right = analyse(pdf)
    text_w = right - left

    build_vocab(pages)               # vocabulary for de-hyphenation

    # regions per page
    find_all_regions(pages, body_size, left, right)
    all_regions = [r for pg in pages for r in pg["regions"]]
    # one figure/table per number: keep the first one that has a box
    best = {}
    for r in all_regions:
        if r["kind"] != "equation":
            k = (r["kind"], r["num"])
            if k not in best or (best[k]["bbox"] is None and r["bbox"] is not None):
                best[k] = r
    dupes = {id(r) for r in all_regions if r["kind"] != "equation" and best[(r["kind"], r["num"])] is not r}
    if dupes:
        all_regions = [r for r in all_regions if id(r) not in dupes]
        for pg in pages:
            pg["regions"] = [r for r in pg["regions"] if id(r) not in dupes]

    # title / authors from page 1 (largest text)
    p1 = pages[0]["lines"]
    max_size = max(l.size() for l in p1 if l.kind != "header")
    title_lines = [l for l in p1 if l.size() >= max_size - 0.5]
    title = " ".join(l.text for l in title_lines)
    title = re.sub(r"\s+", " ", title).strip()
    for l in title_lines:
        l.kind = "title"

    # ---------- images
    images = {}            # name -> bytes
    fig_chapters = []      # (key, file, title, html)
    known = {}
    eq_imgs = {}
    def save(img, name):
        if dither:
            img = dither4(img)
        images[name] = to_jpeg(img)
        if debug_dir:
            os.makedirs(debug_dir, exist_ok=True)
            img.save(os.path.join(debug_dir, name.replace("/", "_").replace(".jpg", ".png")))
        return name

    def inline_image(chars, alt, band=None):
        """Inline math with a glyph glyphs.json doesn't know: a small image of the token,
        sized to the text (height in em from the characters' own box)."""
        pno = chars[0]["page_number"] - 1
        pad = 0.25 * max(c["size"] for c in chars)          # unknown glyphs' ink can overhang their box
        x0, x1 = min(c["x0"] for c in chars) - pad, max(c["x1"] for c in chars) + pad
        # height from the line's ordinary characters: an unknown glyph's own box can be off
        y0, y1 = band if band else (min(c["top"] for c in chars), max(c["bottom"] for c in chars))
        name = f"img/inl_p{pno + 1}_{int(x0)}_{int(y0)}.jpg"
        if name not in images:
            save(eink(render_crop(pdf.pages[pno], (x0, y0, x1, y1), 6.0), gamma=1.2, sharpen=False), name)
        return (f"<img class='inl' src='{name}' alt='{esc(alt)}' "
                f"style='height:{(y1 - y0) / body_size:.2f}em'/>")

    global INLINE_IMAGE
    INLINE_IMAGE = inline_image

    for r in all_regions:
        page = pdf.pages[r["page"]]
        if r["kind"] == "equation":
            img = trim_white(render_crop(page, r["bbox"], 2.4, r.get("blank", ())), pad=4)
            img = eink(fit(img, SCREEN_W - 20, 400), gamma=1.2, sharpen=False)
            name = f"img/eq_p{r['page'] + 1}_{int(r['anchor_y'])}.jpg"
            eq_imgs[id(r)] = save(img, name)
            continue
        key = (r["kind"], r["num"])
        cap_html = join_lines_html(r["caption_lines"], body_size)
        fname = f"{r['kind']}{r['num']}.xhtml"
        known[key] = fname
        label = f"{r['kind'].capitalize()} {r['num']}"
        cap_plain = re.sub(r"<[^>]+>", "", cap_html)
        cap_short = re.sub(r"^(Figure|Fig\.|Table|Tab\.)\s*\d+\s*[:.]\s*", "", cap_plain, flags=re.I)
        cap_short = re.split(r"(?<=\.)\s", cap_short)[0][:90]
        r["label"], r["file"], r["short"] = label, fname, cap_short
        if r["bbox"] is None:
            fig_chapters.append((key, fname, f"{label}: {cap_short}",
                                 f"<h1>{label}</h1>\n<p class='cap'>{cap_html}</p>\n"
                                 f"<p class='note'>This {r['kind']} is printed as text in the paper; "
                                 f"see the text where it is mentioned.</p>"))
            continue
        stem = f"img/{r['kind']}{r['num']}"
        parts = [f"<h1>{label}</h1>", f"<p class='cap'>{cap_html}</p>"]       # caption page
        if r.get("text_lines"):
            # a prose/code listing set as a table: keep it as text
            parts.append(text_table_html(r["text_lines"], r.get("code"), body_size))
            fig_chapters.append((key, fname, f"{label}: {cap_short}", "\n".join(parts)))
            continue
        # content box in PDF points, tightened to the ink
        lo_scale = 2.0
        lo = render_crop(page, r["bbox"], lo_scale)
        tb = ink_box(lo)
        bx0, by0 = max(0.0, r["bbox"][0]), max(0.0, r["bbox"][1])
        content = r["bbox"] if tb is None else (bx0 + tb[0] / lo_scale, by0 + tb[1] / lo_scale,
                                                bx0 + tb[2] / lo_scale, by0 + tb[3] / lo_scale)
        img, rotated = screen_image(page, content, clip=r["bbox"])
        parts.append(page_image_html(save(img, stem + ".jpg"), label, rotated))
        panels = None
        if figures == "panels" and r["kind"] == "figure" and tb is not None:
            panels = xy_panels(lo.crop(tb))
        if panels:
            for i, (px0, py0, px1, py1) in enumerate(panels, 1):
                pb = (content[0] + px0 / lo_scale, content[1] + py0 / lo_scale,
                      content[0] + px1 / lo_scale, content[1] + py1 / lo_scale)
                pimg, prot = screen_image(page, pb, clip=r["bbox"])
                parts.append(page_image_html(save(pimg, f"{stem}_panel{i}.jpg"),
                                             f"{label}, panel {i} of {len(panels)}", prot))
            if debug_dir:
                save_panel_debug(lo.crop(tb), panels, os.path.join(debug_dir, f"{r['kind']}{r['num']}_panels.png"))
        r["panels"] = len(panels) if panels else 0
        fig_chapters.append((key, fname, f"{label}: {cap_short}", "\n".join(parts)))

    # ---------- text flow
    chapters = []          # dicts: title, file, blocks(list of html), subs(list of (id, title, level))
    notes = []

    def new_chapter(t):
        ch = {"title": t, "file": f"ch{len(chapters):02d}.xhtml", "blocks": [], "subs": [], "notes": [],
              "refs": 0}
        chapters.append(ch)
        return ch

    ch = new_chapter("Title and abstract")
    ch["blocks"].append(f"<h1>{esc(title)}</h1>")
    para = []
    pending = []           # figure markers waiting for the paragraph to end
    last_line = None
    front_notes = []       # page-1 footnotes (received dates, affiliations, licence)
    mark_front_notes(pages[0], body_size)

    def ref_start(l):
        """A reference entry starts here: "[12] ..." anywhere, or "12. ..." / a raised
        "12" glued to the author inside the References chapter."""
        if REF_START_RE.match(l.text):
            return True
        in_refs = bool(re.match(r"(?i)(references|bibliography)", ch["title"]))
        return in_refs and (bool(NUM_REF_RE.match(l.text)) or l.sup_number() is not None)

    def flush():
        nonlocal para, ch
        if para:
            is_ref = ref_start(para[0])
            if is_ref:
                ch["refs"] += 1
            elif ch["refs"] >= 3 and re.match(r"(?i)(references|bibliography)", ch["title"]) \
                    and re.match(r"^[A-Z]", para[0].text) and abs(para[0].size() - body_size) < 0.6 \
                    and sum(len(x.text.split()) for x in para) >= 8:      # body-size prose, not a small licence notice
                ch = new_chapter("Appendix")
                ch["blocks"].append("<h1>Appendix</h1>")
            h = link_refs(join_lines_html(para, body_size), known)
            cls = " class='ref'" if is_ref else ""
            ch["blocks"].append(f"<p{cls}>{h}</p>")
            para = []
        while pending:
            ch["blocks"].append(pending.pop(0))

    for pg in pages:
        page_lines = [l for l in pg["lines"] if l.kind not in ("header", "title", "headcont")]
        # two-column check
        bodies = [l for l in page_lines if l.kind == "body"]
        mid = pg["gutter"] or (left + right) / 2
        narrow = [l for l in bodies if (l.x1 - l.x0) < 0.6 * text_w]
        two_col = len(bodies) > 10 and len(narrow) > 0.6 * len(bodies)
        regions = pg["regions"]

        def in_region(l):
            for r in regions:
                if r.get("bbox") is None:
                    continue
                x0, y0, x1, y1 = r["bbox"]
                cy = (l.top + l.bottom) / 2
                rside, lside = side(x0 + 4, x1 - 4, pg["gutter"]), side(l.x0, l.x1, pg["gutter"])
                if rside and lside and rside != lside:
                    continue          # region and line are in different columns
                if r["kind"] == "equation":
                    # tightly set inline-ish equations touch the text line above them: the
                    # line belongs to the equation only if most of its height is inside
                    overlap = min(l.bottom, y1) - max(l.top, y0)
                    if overlap > 0.5 * (l.bottom - l.top) and x0 - 2 <= l.x0 <= x1 + 40:
                        return r
                elif y0 - 1 <= cy <= y1 + 1:
                    return r
            return None

        items = []
        for l in page_lines:
            if l.kind == "caption":
                continue
            r = in_region(l)
            if r is not None or l.kind in ("math", "infig"):
                continue
            col = 0 if (not two_col or l.x0 < mid - 10) else 1
            items.append((col, l.top, "line", l))
        for r in regions:
            col = 0 if (not two_col or r["bbox"] is None or r["bbox"][0] < mid - 10) else 1
            items.append((col, r["anchor_y"], "region", r))
        items.sort(key=lambda it: (it[0], it[1]))

        last_flow_bottom = max([l.bottom for l in page_lines if l.kind == "body"], default=0)

        for col, y, typ, obj in items:
            if typ == "region":
                r = obj
                if r["kind"] == "equation":
                    flush_eq = f"<div class='eq'><img src='{eq_imgs[id(r)]}' alt='{esc(r['text'][:80])}'/>"
                    if r["num"]:
                        flush_eq += f"<span class='eqn'>({r['num']})</span>"
                    flush_eq += "</div>"
                    # equations belong inside the flow: close paragraph first
                    if para:
                        h = link_refs(join_lines_html(para, body_size), known)
                        ch["blocks"].append(f"<p>{h}</p>")
                        para = []
                    ch["blocks"].append(flush_eq)
                    last_line = None
                else:
                    marker = (f"<p class='figref'>&#9656; <a href='{r['file']}'>{r['label']}</a>: "
                              f"{esc(r['short'])} (in Figures and tables)</p>")
                    pending.append(marker)
                continue
            l = obj
            if l.kind == "heading":
                flush()
                if l.level > 1 and ch["refs"] >= 3:
                    ch = new_chapter("Appendix")
                    ch["blocks"].append("<h1>Appendix</h1>")
                htext = html.unescape(re.sub(r"<[^>]+>", "", join_lines_html([l] + l.cont, body_size)))
                if l.level == 1 and re.fullmatch(r"(?i)abstract", htext.strip()) and len(chapters) == 1:
                    ch["blocks"].append(f"<h2>{esc(htext)}</h2>")      # stays in "Title and abstract"
                elif l.level == 1:
                    ch = new_chapter(htext)
                    ch["blocks"].append(f"<h1>{esc(htext)}</h1>")
                else:
                    hid = f"s{len(ch['subs'])}"
                    tag = "h2" if l.level == 2 else "h3"
                    ch["blocks"].append(f"<{tag} id='{hid}'>{esc(htext)}</{tag}>")
                    ch["subs"].append((hid, htext, l.level))
                last_line = None
                continue
            if l.kind == "note":
                front_notes.append(l)
                continue
            if getattr(l, "refs_start", False):
                flush()                     # reference list without a heading
                ch = new_chapter("References")
                ch["blocks"].append("<h1>References</h1>")
                last_line = None
            if l.kind == "other":
                # footnotes: small text below the last body line of the page
                if l.size() < 0.95 * body_size and l.top > last_flow_bottom and len(l.text) > 3:
                    ch["notes"].append(join_lines_html([l], body_size))
                elif ref_start(l) and re.match(r"(?i)(references|bibliography)", ch["title"]):
                    flush()                 # a reference entry starts here
                    para.append(l)
                    last_line = l
                elif para and ch["refs"] >= 1:
                    para.append(l)          # e.g. a URL line inside a reference
                    last_line = l
                elif l.size() >= 0.85 * body_size and len(l.text.split()) >= 3:
                    flush()
                    ch["blocks"].append(f"<p class='small'>{join_lines_html([l], body_size)}</p>")
                continue
            # body text: decide whether this line starts a new paragraph
            new_para = False
            if last_line is None:
                new_para = not para
            else:
                same_page = last_line.page == l.page
                gap = l.top - last_line.bottom if same_page else 0
                prev_short = last_line.x1 < last_line.cr - 0.06 * (last_line.cr - last_line.cl)
                if same_page and gap > 0.55 * body_size:
                    new_para = True
                elif prev_short and re.search(r"[.:?!]\W*$", last_line.text):
                    new_para = True
                elif ref_start(l):
                    new_para = True
            if new_para:
                flush()
            para.append(l)
            last_line = l
    flush()
    chapters[0]["notes"][:0] = group_notes(front_notes, body_size)

    for c in chapters:
        if c["notes"]:
            c["blocks"].append("<h3>Notes</h3>")
            c["blocks"] += [f"<p class='small'>{n}</p>" for n in c["notes"]]

    INLINE_IMAGE = None
    write_epub(out_path, title, chapters, fig_chapters, images)
    return {"chapters": len(chapters), "figures": sum(1 for k in known if k[0] == "figure"),
            "panels": sum(r.get("panels", 0) for r in all_regions),
            "tables": sum(1 for k in known if k[0] == "table"), "equations": len(eq_imgs),
            "images": len(images)}


# ---------------------------------------------------------------- epub
CSS = """body{font-family:serif;line-height:1.45;margin:0 .3em}
h1{font-size:1.35em;margin:.2em 0 .6em}
h2{font-size:1.15em;margin:1.2em 0 .4em}
h3{font-size:1.02em;margin:1em 0 .3em}
p{margin:0 0 .6em;text-align:left}
p.ref,p.small{font-size:.85em}
p.cap{font-size:.9em}
p.note{font-size:.8em;font-style:italic}
p.figref{font-size:.85em;font-style:italic;margin:.4em 0 .8em}
.pb{page-break-before:always}
div.img{text-align:center;margin:.4em 0}
div.img img{max-width:100%;max-height:92vh}
p.listing{font-size:.85em;margin:0 0 .4em}
pre.code{font-family:monospace;font-size:.75em;white-space:pre-wrap;margin:.4em 0}
div.eq{text-align:center;margin:.5em 0}
div.eq img{max-width:100%}
.eqn{font-size:.85em;margin-left:.4em}
img.inl{vertical-align:-0.25em}
a{color:inherit}"""


def xhtml(title, body):
    return f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" lang="en" xml:lang="en">
<head><meta charset="utf-8"/><title>{esc(title)}</title><link rel="stylesheet" type="text/css" href="style.css"/></head>
<body>
{body}
</body>
</html>"""


def write_epub(path, title, chapters, fig_chapters, images):
    book_id = f"urn:uuid:{uuid.uuid4()}"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    fig_chapters = sorted(fig_chapters, key=lambda f: (f[0][0] != "figure", int(f[0][1])))
    files = []                       # (id, href, title, html)
    for i, ch in enumerate(chapters):
        files.append((f"c{i}", ch["file"], ch["title"], xhtml(ch["title"], "\n".join(ch["blocks"]))))
    figs_intro = "<h1>Figures and tables</h1><p class='note'>Each figure and table has its own entry in the table of contents.</p>"
    files.append(("figs", "figures.xhtml", "Figures and tables", xhtml("Figures and tables", figs_intro)))
    for j, (key, fname, t, body) in enumerate(fig_chapters):
        files.append((f"f{j}", fname, t, xhtml(t, body)))

    # nav
    nav = ["<nav epub:type='toc' id='toc'><h1>Contents</h1><ol>"]
    for ch in chapters:
        nav.append(f"<li><a href='{ch['file']}'>{esc(ch['title'])}</a>")
        subs = [s for s in ch["subs"] if s[2] == 2]
        if subs:
            nav.append("<ol>" + "".join(f"<li><a href='{ch['file']}#{sid}'>{esc(st)}</a></li>"
                                        for sid, st, _ in subs) + "</ol>")
        nav.append("</li>")
    nav.append("<li><a href='figures.xhtml'>Figures and tables</a><ol>")
    for key, fname, t, _ in fig_chapters:
        nav.append(f"<li><a href='{fname}'>{esc(t)}</a></li>")
    nav.append("</ol></li></ol></nav>")
    nav_html = xhtml("Contents", "".join(nav))

    # ncx (flat, for older readers)
    order = 0
    points = []
    for _, href, t, _ in files:
        order += 1
        points.append(f"<navPoint id='n{order}' playOrder='{order}'><navLabel><text>{esc(t)}</text>"
                      f"</navLabel><content src='{href}'/></navPoint>")
    ncx = f"""<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
<head><meta name="dtb:uid" content="{book_id}"/></head>
<docTitle><text>{esc(title)}</text></docTitle><navMap>{''.join(points)}</navMap></ncx>"""

    manifest = ["<item id='nav' href='nav.xhtml' media-type='application/xhtml+xml' properties='nav'/>",
                "<item id='ncx' href='toc.ncx' media-type='application/x-dtbncx+xml'/>",
                "<item id='css' href='style.css' media-type='text/css'/>"]
    for fid, href, _, _ in files:
        manifest.append(f"<item id='{fid}' href='{href}' media-type='application/xhtml+xml'/>")
    for k, name in enumerate(sorted(images)):
        manifest.append(f"<item id='i{k}' href='{name}' media-type='image/jpeg'/>")
    spine = "".join(f"<itemref idref='{fid}'/>" for fid, _, _, _ in files)
    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:identifier id="bookid">{book_id}</dc:identifier><dc:title>{esc(title)}</dc:title>
<dc:language>en</dc:language><meta property="dcterms:modified">{now}</meta></metadata>
<manifest>{''.join(manifest)}</manifest><spine toc="ncx">{spine}</spine></package>"""

    with zipfile.ZipFile(path, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>
<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>""",
                   compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", opf, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/toc.ncx", ncx, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/nav.xhtml", nav_html, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/style.css", CSS, compress_type=zipfile.ZIP_DEFLATED)
        for _, href, _, content in files:
            z.writestr(f"OEBPS/{href}", content, compress_type=zipfile.ZIP_DEFLATED)
        for name, data in images.items():
            z.writestr(f"OEBPS/{name}", data, compress_type=zipfile.ZIP_STORED)


# ---------------------------------------------------------------- --label-glyphs
# Draws each unknown or inferred glyph of a paper from its embedded font, guesses the
# symbol by shape against a standard math font, and lets the user confirm the mapping.
# Needs fontTools; the shape guesses also need a math font on the system.
REF_FONT_FILES = [  # (path, ttc index); first ones found are used for shape guesses
    (r"C:\Windows\Fonts\cambria.ttc", 1), (r"C:\Windows\Fonts\timesi.ttf", 0),
    (r"C:\Windows\Fonts\times.ttf", 0), (r"C:\Windows\Fonts\seguisym.ttf", 0),
    ("/System/Library/Fonts/Supplemental/STIXTwoMath.otf", 0), ("/Library/Fonts/STIXTwoMath.otf", 0),
    ("/System/Library/Fonts/Supplemental/Times New Roman Italic.ttf", 0),
    ("/usr/share/fonts/opentype/stix/STIXTwoMath-Regular.otf", 0),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSerif-Italic.ttf", 0),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 0)]
GUESS_CHARS = ("αβγδεϵζηθϑικλμνξπϖρϱσςτυφϕχψωΓΔΘΛΞΠΣΥΦΨΩ"
               "∑∏∐∫∬∮∂∇√∞±∓×÷·∘∗⋆†‡°′″∝∼≃≅≈≠≡≤≥⩽⩾≪≫≺≻⊂⊃⊆⊇∈∉∋∪∩∧∨¬∀∃∅⊕⊗⊙⊥∥‖|"
               "→←↑↓↔⇒⇐⇔↦⟨⟩⌊⌋⌈⌉()[]{}/\\<>=+−≔⋯…ℓℏℜℑℵ℘ℝℕℤℚℂ∠△□◦•ˆˇ˜¯˘˙¨´`"
               "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
COMBINING_NAMES = {"\u20d7": "vector arrow (accent)", "\u0302": "hat (accent)", "\u0303": "tilde (accent)",
                   "\u0304": "bar (accent)", "\u0307": "dot (accent)", "\u0308": "double dot (accent)"}


def _flat_contours(charstring):
    from fontTools.pens.basePen import BasePen

    class Pen(BasePen):
        def __init__(self):
            super().__init__(None)
            self.contours, self.cur = [], []

        def _moveTo(self, pt):
            self.cur = [pt]

        def _lineTo(self, pt):
            self.cur.append(pt)

        def _curveToOne(self, p1, p2, p3):
            p0 = self.cur[-1]
            for t in np.linspace(0, 1, 12)[1:]:
                m = 1 - t
                self.cur.append((m ** 3 * p0[0] + 3 * m * m * t * p1[0] + 3 * m * t * t * p2[0] + t ** 3 * p3[0],
                                 m ** 3 * p0[1] + 3 * m * m * t * p1[1] + 3 * m * t * t * p2[1] + t ** 3 * p3[1]))

        def _closePath(self):
            if self.cur:
                self.contours.append(self.cur)
            self.cur = []

        _endPath = _closePath
    pen = Pen()
    charstring.draw(pen)
    return pen.contours


def _raster(contours, px=96):
    from PIL import ImageDraw
    pts = [q for c in contours for q in c]
    if not pts:
        return None
    xs, ys = [q[0] for q in pts], [q[1] for q in pts]
    scale = px / max(max(xs) - min(xs), max(ys) - min(ys), 1)
    W, H = int((max(xs) - min(xs)) * scale) + 9, int((max(ys) - min(ys)) * scale) + 9
    acc = np.zeros((H, W), bool)
    for c in contours:                          # even-odd fill
        m = Image.new("1", (W, H), 0)
        ImageDraw.Draw(m).polygon([((x - min(xs)) * scale + 4, (max(ys) - y) * scale + 4) for x, y in c], fill=1)
        acc ^= np.asarray(m)
    return Image.fromarray(np.where(acc, 0, 255).astype("uint8"))


def embedded_glyph_image(pdf, basefont, glyph_name):
    """The glyph drawn from the font program embedded in the PDF, or None."""
    from pdfminer.pdftypes import resolve1
    for p in pdf.pages:
        fonts = resolve1(p.page_obj.resources.get("Font", {})) if p.page_obj.resources else {}
        for ref in (fonts or {}).values():
            f = resolve1(ref)
            if str(resolve1(f.get("BaseFont", ""))).strip("/'") != basefont:
                continue
            fd = resolve1(f.get("FontDescriptor") or {}) or {}
            try:
                if "FontFile3" in fd:
                    from fontTools.cffLib import CFFFontSet
                    cff = CFFFontSet()
                    cff.decompile(io.BytesIO(resolve1(fd["FontFile3"]).get_data()), None)
                    cs = cff[cff.fontNames[0]].CharStrings
                elif "FontFile" in fd:
                    import tempfile
                    from fontTools.t1Lib import T1Font
                    stream = resolve1(fd["FontFile"])
                    data = stream.get_data()
                    l1 = int(resolve1(stream.get("Length1", len(data))))
                    l2 = int(resolve1(stream.get("Length2", len(data) - l1)))
                    data = data[:l1 + l2] + b"\n" + b"0" * 512 + b"\ncleartomark\n"   # trailer PDFs drop
                    with tempfile.NamedTemporaryFile(delete=False, suffix=".pfa") as tmp:
                        tmp.write(data)
                    t1 = T1Font(tmp.name)
                    t1.parse()
                    os.remove(tmp.name)
                    cs = t1["CharStrings"]
                else:
                    return None
                return _raster(_flat_contours(cs[glyph_name])) if glyph_name in cs else None
            except Exception:
                return None
    return None


def _shape_vec(img, n=32):
    a = np.asarray(img.convert("L")) < 128
    if not a.any():
        return None, 1.0
    ys, xs = np.where(a)
    a = a[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    h, w = a.shape
    k = (n - 4) / max(h, w)
    im = Image.fromarray((a * 255).astype("uint8")).resize((max(1, round(w * k)), max(1, round(h * k))), Image.LANCZOS)
    canvas = Image.new("L", (n, n), 0)
    canvas.paste(im, ((n - im.width) // 2, (n - im.height) // 2))
    v = np.asarray(canvas.filter(ImageFilter.GaussianBlur(1.2)), dtype=float)
    v -= v.mean()
    norm = np.linalg.norm(v)
    return (v / norm if norm else v), w / h


def shape_references():
    from PIL import ImageDraw, ImageFont
    refs = []
    for path, idx in REF_FONT_FILES:
        if not os.path.exists(path):
            continue
        font = ImageFont.truetype(path, 96, index=idx)
        for ch in GUESS_CHARS:
            if font.getmask(ch).getbbox() is None:
                continue
            img = Image.new("L", (200, 200), 255)
            ImageDraw.Draw(img).text((50, 30), ch, font=font, fill=0)
            v, asp = _shape_vec(img)
            if v is not None:
                refs.append((ch, v, asp))
    return refs


def shape_guesses(img, refs, k=3):
    v, asp = _shape_vec(img)
    if v is None:
        return []
    best = {}
    for ch, rv, rasp in refs:
        score = float((v * rv).sum()) - 0.35 * abs(np.log(asp / rasp))
        best[ch] = max(best.get(ch, -9), score)
    return sorted(best.items(), key=lambda kv: -kv[1])[:k]


def label_glyphs(pdf_path, out_dir=None, ask=None):
    """Show the paper's unknown and inferred glyphs (contact sheet + list) and, with
    `ask` (a function like input), confirm them into glyphs.json."""
    from PIL import ImageDraw, ImageFont
    pdf = pdfplumber.open(pdf_path)
    load_font_glyph_names(pdf)
    found = {}
    for p in pdf.pages:
        cs = page_chars(p)
        for i, c in enumerate(cs):
            if not c["text"].startswith("(cid:"):
                continue
            code = int(c["text"][5:-1])
            ch, status, key = glyph_entry(c["fontname"], code)
            if status not in ("unknown", "inferred"):
                continue
            g = found.setdefault((c["fontname"], key), {"code": code, "char": ch, "status": status, "uses": 0})
            g["uses"] += 1
            if "context" not in g:
                def t(d):
                    return "\u25af" if d["text"].startswith("(cid:") else char_text(d)
                g["context"] = "".join(t(d) for d in cs[max(0, i - 8):i]) + "\u27e6?\u27e7" + \
                    "".join(t(d) for d in cs[i + 1:i + 9])
    if not found:
        print(f"{pdf_path}: every glyph is known; nothing to label")
        return 0
    refs = shape_references()
    items = sorted(found.items(), key=lambda kv: (short_font(kv[0][0]), kv[0][1]))
    tiles = []
    label_font = None
    for path, idx in REF_FONT_FILES[3:4] + REF_FONT_FILES[-1:]:
        if os.path.exists(path):
            label_font = ImageFont.truetype(path, 13, index=idx)
            break
    for n, ((basefont, key), g) in enumerate(items, 1):
        img = embedded_glyph_image(pdf, basefont, key) if not key.startswith("#") else None
        g["guesses"] = shape_guesses(img, refs) if img is not None and refs else []
        g["proposal"] = g["char"] if g["status"] == "inferred" else (g["guesses"][0][0] if g["guesses"] else "")
        t = Image.new("RGB", (330, 150), "white")
        d = ImageDraw.Draw(t)
        d.text((6, 4), f"{n}. {short_font(basefont)[:24]} /{key}  x{g['uses']}", fill=(0, 0, 0), font=label_font)
        d.rectangle([6, 24, 100, 118], outline=(180, 180, 180))
        if img is not None:
            im = img.copy()
            im.thumbnail((86, 86))
            t.paste(im.convert("RGB"), (8 + (90 - im.width) // 2, 26 + (90 - im.height) // 2))
        lines = ([(f"inferred: {g['char']}", (0, 0, 160))] if g["status"] == "inferred" else []) + \
            [(f"{ch}  {sc:.2f}", (200, 0, 0) if not k else (0, 0, 0)) for k, (ch, sc) in enumerate(g["guesses"])]
        for k, (txt, col) in enumerate(lines[:3]):
            d.text((112, 30 + 30 * k), txt, fill=col, font=label_font)
        d.text((6, 126), g["context"][:42], fill=(90, 90, 90), font=label_font)
        tiles.append(t)
    cols = 4
    sheet = Image.new("RGB", (cols * 334 + 4, ((len(tiles) + cols - 1) // cols) * 154 + 4), (205, 205, 205))
    for i, t in enumerate(tiles):
        sheet.paste(t, (4 + (i % cols) * 334, 4 + (i // cols) * 154))
    stem = os.path.splitext(os.path.basename(pdf_path))[0]
    sheet_path = os.path.join(out_dir or os.path.dirname(os.path.abspath(pdf_path)), stem + "_glyphs.png")
    sheet.save(sheet_path)
    print(f"{len(items)} glyphs to check; contact sheet: {sheet_path}")
    for n, ((basefont, key), g) in enumerate(items, 1):
        prop = g["proposal"]
        what = COMBINING_NAMES.get(prop, prop)
        others = " ".join(ch for ch, _ in g["guesses"][1:])
        print(f"  {n:>2}. {short_font(basefont)} /{key} ({g['uses']} uses) {g['status']}: "
              f"{what or '?'}{'   other guesses: ' + others if others else ''}   context: {g['context']}")
    if ask is None:
        print("Run in a terminal to confirm these into glyphs.json.")
        return 0
    print("For each glyph: Enter = accept the proposal, or type the right character(s) "
          "(or U+20D7 style code), s = skip, q = stop.")
    db = glyph_db()
    changed = 0
    for n, ((basefont, key), g) in enumerate(items, 1):
        try:
            ans = ask(f"{n}. {short_font(basefont)} /{key} "
                      f"[{COMBINING_NAMES.get(g['proposal'], g['proposal']) or 'no guess'}]: ").strip()
        except EOFError:
            break
        if ans.lower() == "q":
            break
        if ans.lower() == "s" or (not ans and not g["proposal"]):
            continue
        ch = g["proposal"] if not ans else (chr(int(ans[2:], 16)) if re.fullmatch(r"[Uu]\+[0-9A-Fa-f]{4,5}", ans) else ans)
        set_glyph(db, short_font(basefont), key, g["code"], ch)
        changed += 1
    if changed:
        with open(GLYPHS_PATH, "w", encoding="utf-8") as f:
            json.dump(db, f, ensure_ascii=False, indent=1)
        print(f"saved {changed} confirmed glyphs to {GLYPHS_PATH}")
    return 0


def set_glyph(db, font, key, code, ch):
    """Record a confirmed mapping: by glyph name in the font's family table (created if
    needed), or by code for fonts without glyph names."""
    entry = {"char": ch, "status": "confirmed"}
    if key.startswith("#"):
        db["codes"].setdefault(font, {})[str(code)] = entry
        return
    for fam in db["fonts"]:
        if any(m in font for m in fam["match"]):
            fam["glyphs"][key] = entry
            return
    db["fonts"].append({"match": [re.sub(r"\d+$", "", font)], "glyphs": {key: entry}})


def main():
    ap = argparse.ArgumentParser(description="Convert research PDFs into e-ink friendly EPUBs.")
    ap.add_argument("pdf", nargs="+")
    ap.add_argument("-o", "--out", help="output .epub (one PDF only; default: next to the PDF)")
    ap.add_argument("--out-dir", help="write each EPUB into this folder instead of next to its PDF")
    ap.add_argument("--figures", choices=("simple", "panels"), default="panels",
                    help="simple: caption page + one full-figure page; panels (default): also one page "
                         "per panel when a figure splits cleanly into 2-6 panels")
    ap.add_argument("--dither", action="store_true", help="4-level gray dithering for images")
    ap.add_argument("--debug-dir", help="also save every image as PNG here for checking")
    ap.add_argument("--label-glyphs", action="store_true",
                    help="instead of converting: show the paper's unknown/inferred math glyphs with "
                         "guesses and confirm them into glyphs.json (needs fonttools)")
    a = ap.parse_args()
    if a.label_glyphs:
        ask = input if sys.stdin.isatty() else None
        for pdf_path in a.pdf:
            label_glyphs(pdf_path, a.out_dir, ask)
        return 0
    if a.out and len(a.pdf) > 1:
        ap.error("-o/--out takes one PDF; use --out-dir for several")
    if a.out_dir:
        os.makedirs(a.out_dir, exist_ok=True)
    failed = 0
    for pdf_path in a.pdf:
        stem = os.path.splitext(os.path.basename(pdf_path))[0]
        out = a.out or os.path.join(a.out_dir or os.path.dirname(os.path.abspath(pdf_path)), stem + ".epub")
        part = out + ".part"     # finished files only appear under the final name (calibre auto-add)
        print(f"converting {pdf_path}")
        try:
            stats = convert(pdf_path, part, dither=a.dither, debug_dir=a.debug_dir, figures=a.figures)
            os.replace(part, out)
            print(f"  wrote {out}: {stats}")
        except Exception:
            failed += 1
            traceback.print_exc()
            if os.path.exists(part):
                os.remove(part)
            print(f"  FAILED: {pdf_path}")
    if len(a.pdf) > 1:
        print(f"done: {len(a.pdf) - failed} converted, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
