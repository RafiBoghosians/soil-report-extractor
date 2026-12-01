"""Turn a PDF or photo into pages of positioned words and rows.

Every word keeps its page and bounding box. Everything later in the pipeline
refers to words by id, so a value can always be traced back to the exact place
it was printed. The model never invents a location: code looks it up.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median

import pdfplumber
import pypdfium2
from PIL import Image, ImageOps

from . import tracing

OCR_LANGS = "eng+ita+nld+deu+fra+spa+rus"
OCR_DPI = 300
MIN_TEXT_WORDS = 8  # fewer words than this on a PDF page: treat it as a scan

NUMBER_RE = re.compile(r"^[<>≤≥]?\s*[-+]?\d[\d.,]*$")


@dataclass
class Word:
    id: str
    page: int
    text: str
    x0: float
    top: float
    x1: float
    bottom: float

    @property
    def yc(self) -> float:
        return (self.top + self.bottom) / 2

    @property
    def h(self) -> float:
        return self.bottom - self.top

    @property
    def bbox(self) -> list[float]:
        return [round(self.x0, 1), round(self.top, 1), round(self.x1, 1), round(self.bottom, 1)]

    @property
    def is_number(self) -> bool:
        return bool(NUMBER_RE.match(self.text)) and any(c.isdigit() for c in self.text)


@dataclass
class Row:
    id: str
    page: int
    words: list[Word]

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def top(self) -> float:
        return min(w.top for w in self.words)


@dataclass
class Page:
    number: int  # 1-based
    width: float
    height: float
    source: str  # "text" (PDF text layer) or "ocr"
    words: list[Word] = field(default_factory=list)
    rows: list[Row] = field(default_factory=list)
    image: Image.Image | None = None


@dataclass
class Document:
    path: str
    sha256: str
    pages: list[Page]
    decimal_separator: str = "."
    # Text in the PDF text layer that a person cannot see on the page. It is kept
    # out of both readers and reported, because a lab report has no reason to hide text.
    hidden: list[dict] = field(default_factory=list)

    def word(self, wid: str) -> Word | None:
        return self._index.get(wid)

    def row_of(self, wid: str) -> Row | None:
        return self._row_index.get(wid)

    def build_index(self) -> None:
        self._index = {w.id: w for p in self.pages for w in p.words}
        self._row_index = {w.id: r for p in self.pages for r in p.rows for w in r.words}


def _render(pdf: pypdfium2.PdfDocument, i: int, dpi: int) -> Image.Image:
    return pdf[i].render(scale=dpi / 72).to_pil()


VIS_DPI = 150
MIN_VISIBLE_HEIGHT = 2.5  # points; below this no one can read it on paper
MIN_INK_CONTRAST = 60  # grey levels between the darkest and lightest pixel in the word's box


def _hidden_reason(w: Word, grey: Image.Image, page: Page) -> str | None:
    """Why a text-layer word is not visible on the rendered page, or None if it is.

    The check is on rendered pixels, not on PDF attributes: white text, text under
    a box, text off the page and text with an invisible render mode all leave no
    ink in their box. A scanned PDF with an OCR text layer passes, because the
    scan supplies the ink under the (invisible) text.
    """
    if w.h < MIN_VISIBLE_HEIGHT:
        return "too_small"
    if w.x1 <= 0 or w.bottom <= 0 or w.x0 >= page.width or w.top >= page.height:
        return "off_page"
    k = VIS_DPI / 72
    box = (int(w.x0 * k), int(w.top * k), max(int(w.x1 * k), int(w.x0 * k) + 1), max(int(w.bottom * k), int(w.top * k) + 1))
    lo, hi = grey.crop(box).getextrema()
    return None if hi - lo >= MIN_INK_CONTRAST else "no_ink"


def _ocr_words(img: Image.Image, page_no: int, scale: float) -> list[Word]:
    import pytesseract

    # Lab reports print values in coloured boxes; OCR reads dark-on-white much better.
    # Grey + contrast stretch + threshold turns light fills white and keeps the digits.
    grey = ImageOps.autocontrast(img.convert("L"), cutoff=1)
    if grey.width < 2000:
        scale *= grey.width / 2400
        grey = grey.resize((2400, int(grey.height * 2400 / grey.width)), Image.LANCZOS)
    bw = grey.point(lambda v: 255 if v > 150 else 0)
    data = pytesseract.image_to_data(bw, lang=OCR_LANGS, config="--psm 6", output_type=pytesseract.Output.DICT)
    words = []
    for i, text in enumerate(data["text"]):
        text = (text or "").strip()
        if not text or float(data["conf"][i]) < 0:
            continue
        x, y, w, h = (data[k][i] * scale for k in ("left", "top", "width", "height"))
        words.append(Word("", page_no, text, x, y, x + w, y + h))
    # OCR with Cyrillic enabled returns look-alike letters inside Latin text ("К.О" for "K.O").
    # On a page that is mostly Latin script, map them back.
    latin = sum(1 for w in words for c in w.text if "a" <= c.lower() <= "z")
    cyr = sum(1 for w in words for c in w.text if "Ѐ" <= c <= "ӿ")
    if latin > 4 * cyr:
        for w in words:
            w.text = w.text.translate(_HOMOGLYPHS)
    return words


_HOMOGLYPHS = str.maketrans("АВЕКМНОРСТХаеорсхуІі", "ABEKMHOPCTXaeopcxyIi")


def load(path: str | Path, keep_images: bool = False) -> Document:
    """Read a PDF or photo into pages of positioned words and rows (traced as layout.load)."""
    with tracing.span("layout.load", soilx__file_type=Path(path).suffix.lower()) as sp:
        doc = _load(path, keep_images)
        tracing.set_attrs(sp, soilx__pages=len(doc.pages), soilx__ocr_pages=sum(p.source == "ocr" for p in doc.pages),
                          soilx__words=sum(len(p.words) for p in doc.pages), soilx__hidden_words=len(doc.hidden),
                          soilx__decimal_separator=doc.decimal_separator)
        return doc


def _load(path: str | Path, keep_images: bool) -> Document:
    path = Path(path)
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    pages: list[Page] = []
    hidden: list[dict] = []

    if path.suffix.lower() == ".pdf":
        pdfium = pypdfium2.PdfDocument(raw)
        with pdfplumber.open(path) as pdf:
            for i, p in enumerate(pdf.pages):
                with tracing.span("layout.page", soilx__page=i + 1) as sp:
                    words = [
                        Word("", i + 1, w["text"], w["x0"], w["top"], w["x1"], w["bottom"])
                        for w in p.extract_words(x_tolerance=1.5, y_tolerance=2)
                    ]
                    page = Page(i + 1, float(p.width), float(p.height), "text", words)
                    if words:
                        grey = _render(pdfium, i, VIS_DPI).convert("L")
                        kept = []
                        for w in words:
                            reason = _hidden_reason(w, grey, page)
                            if reason:
                                hidden.append({"page": i + 1, "text": w.text, "bbox": w.bbox, "reason": reason})
                            else:
                                kept.append(w)
                        page.words = words = kept
                    if len(words) < MIN_TEXT_WORDS:
                        img = _render(pdfium, i, OCR_DPI)
                        page.words = _ocr_words(img, i + 1, 72 / OCR_DPI)
                        page.source = "ocr"
                    if keep_images:
                        page.image = _render(pdfium, i, 110)
                    pages.append(page)
                    tracing.set_attrs(sp, soilx__source=page.source, soilx__words=len(page.words),
                                      soilx__hidden_words=sum(h["page"] == i + 1 for h in hidden))
    else:
        img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
        page = Page(1, float(img.width), float(img.height), "ocr", _ocr_words(img, 1, 1.0))
        if keep_images:
            page.image = img
        pages.append(page)

    for page in pages:
        page.rows = group_rows(page)
        merge_scripts(page)
        page.words = [w for r in page.rows for w in r.words]
        for j, w in enumerate(page.words):
            w.id = f"p{page.number}w{j}"

    doc = Document(str(path), sha, pages, hidden=hidden)
    doc.decimal_separator = detect_decimal_separator(doc)
    doc.build_index()
    return doc


def group_rows(page: Page) -> list[Row]:
    """Cluster words into visual rows by vertical centre.

    Labels and values printed in separate text blocks (the AGRI 2000 report puts
    its values in a green column a few points higher than the labels) still end
    up on one row, because rows are built from geometry, not from text order.
    """
    if not page.words:
        return []
    h = median(w.h for w in page.words)
    tol = 0.55 * h
    text_words = [w for w in page.words if not w.is_number]
    numbers = [w for w in page.words if w.is_number]

    rows: list[list[Word]] = []
    for w in sorted(text_words, key=lambda w: w.yc):
        if rows:
            cur = rows[-1]
            centre = sum(x.yc for x in cur) / len(cur)
            if abs(w.yc - centre) <= tol:
                cur.append(w)
                continue
        rows.append([w])
    centres = [sum(x.yc for x in r) / len(r) for r in rows]

    # Snap each column of numbers to the text rows. A column printed in its own
    # boxes can sit a few points off its labels; one offset per column fixes that.
    columns: list[list[Word]] = []
    for w in sorted(numbers, key=lambda w: (w.x0 + w.x1) / 2):
        xc = (w.x0 + w.x1) / 2
        for col in reversed(columns[-3:]):
            same_x = abs(xc - sum((x.x0 + x.x1) / 2 for x in col) / len(col)) < 12
            same_line = any(abs(x.yc - w.yc) <= tol for x in col)
            if same_x and not same_line:
                col.append(w)
                break
        else:
            columns.append([w])

    loose: list[Word] = []
    for col in columns:
        col.sort(key=lambda w: w.yc)
        for w, i in zip(col, _align(col, centres, max_dist=1.0 * h, skip_cost=1.0 * h)):
            if i is None:
                loose.append(w)
            else:
                rows[i].append(w)

    for w in sorted(loose, key=lambda w: w.yc):
        placed = False
        for r in rows:
            if all(x.is_number for x in r) and abs(sum(x.yc for x in r) / len(r) - w.yc) <= tol:
                r.append(w)
                placed = True
                break
        if not placed:
            rows.append([w])
    rows.sort(key=lambda r: sum(x.yc for x in r) / len(r))
    out = []
    for k, ws in enumerate(rows):
        ws.sort(key=lambda w: w.x0)
        out.append(Row(f"p{page.number}r{k}", page.number, ws))
    return out


def _align(col: list[Word], centres: list[float], max_dist: float, skip_cost: float) -> list[int | None]:
    """Order-preserving match of a column of numbers to text rows (sequence alignment).

    Each number goes to at most one row and each row takes at most one number from
    the column; the order top to bottom is kept. This survives values printed in
    boxes that drift a few points away from their labels further down the page.
    """
    n, m = len(col), len(centres)
    INF = float("inf")
    # cost[i][j]: best cost placing the first i numbers using the first j rows
    cost = [[INF] * (m + 1) for _ in range(n + 1)]
    back: list[list[tuple[int, int, int | None] | None]] = [[None] * (m + 1) for _ in range(n + 1)]
    for j in range(m + 1):
        cost[0][j] = 0.0
    for i in range(1, n + 1):
        y = col[i - 1].yc
        cost[i][0] = cost[i - 1][0] + skip_cost
        back[i][0] = (i - 1, 0, None)
        for j in range(1, m + 1):
            best, arg = cost[i][j - 1], (i, j - 1, -1)  # row j unused
            c = cost[i - 1][j] + skip_cost  # number i stays loose
            if c < best:
                best, arg = c, (i - 1, j, None)
            d = abs(centres[j - 1] - y)
            if d <= max_dist:
                c = cost[i - 1][j - 1] + d
                if c < best:
                    best, arg = c, (i - 1, j - 1, j - 1)
            cost[i][j], back[i][j] = best, arg
    out: list[int | None] = [None] * n
    i, j = n, m
    while i > 0:
        pi, pj, row = back[i][j]
        if row is not None and row >= 0 and pi == i - 1:
            out[i - 1] = row
        i, j = pi, pj
    return out


def merge_scripts(page: Page) -> None:
    """Glue sub- and superscript digits to the word they belong to: P 2 O 5 -> P2O5, 4 CEC -> 4CEC.

    Otherwise a chemical formula or a footnote marker looks like a measured value.
    """
    if not page.words:
        return
    body = median(w.h for w in page.words)
    for row in page.rows:
        ws = row.words
        i = 0
        while i < len(ws):
            w = ws[i]
            small = w.h < 0.8 * body and re.fullmatch(r"\d{1,2}", w.text)
            if small:
                prev = ws[i - 1] if i > 0 else None
                nxt = ws[i + 1] if i + 1 < len(ws) else None
                if prev and w.x0 - prev.x1 < 2.5 and not prev.is_number:
                    prev.text += w.text
                    prev.x1 = max(prev.x1, w.x1)
                    del ws[i]
                    continue
                if nxt and nxt.x0 - w.x1 < 2.5 and not nxt.is_number:
                    nxt.text = w.text + nxt.text
                    nxt.x0 = min(nxt.x0, w.x0)
                    del ws[i]
                    continue
            i += 1
        # a formula split around a subscript: "P2" "O5" -> "P2O5"
        i = 0
        while i + 1 < len(ws):
            a, b = ws[i], ws[i + 1]
            if re.fullmatch(r"\(?[A-Z][a-z]?\d", a.text) and re.fullmatch(r"[A-Z][a-z]?\d?\)?:?", b.text) and b.x0 - a.x1 < 2.5:
                a.text += b.text
                a.x1 = b.x1
                del ws[i + 1]
                continue
            i += 1


def detect_decimal_separator(doc: Document) -> str:
    comma = dot = 0
    for p in doc.pages:
        for w in p.words:
            t = w.text.lstrip("<>≤≥")
            if re.fullmatch(r"\d+,\d{1,2}", t):
                comma += 1
            elif re.fullmatch(r"\d+\.\d{1,2}", t):
                dot += 1
    return "," if comma > dot else "."


def layout_text(page: Page, tag_numbers: bool = True, char_w: float | None = None,
                mask: dict[str, str] | None = None) -> str:
    """Render a page as monospaced text that keeps the columns lined up.

    Numeric words are tagged with their id, e.g. `8,24{p1w52}`, so the model can
    point at the exact printed value instead of retyping it. Words in `mask`
    (personal data, see redact.py) are printed as their token, e.g. `[PARTY]`.
    """
    mask = mask or {}
    if not page.rows:
        return ""
    if char_w is None:
        widths = [(w.x1 - w.x0) / max(len(w.text), 1) for w in page.words if len(w.text) > 2]
        char_w = median(widths) if widths else 5.0
    lines = []
    for row in page.rows:
        line = ""
        for w in row.words:
            col = int(w.x0 / char_w)
            if len(line) < col:
                line += " " * (col - len(line))
            elif line:
                line += " "
            if w.id in mask:
                line += mask[w.id]
            else:
                line += f"{w.text}{{{w.id}}}" if tag_numbers and w.is_number else w.text
        lines.append(line.rstrip())
        heads = column_headers(page, row, mask)
        if heads:
            lines.append("    (columns: " + " | ".join(
                f"{w.text}{{{w.id}}} = {heads[w.id]}" for w in row.words if w.id in heads and w.id not in mask) + ")")
    return "\n".join(lines)


def _phrases(row: Row, gap: float, mask: dict[str, str] | None = None) -> list[tuple[float, float, str]]:
    mask = mask or {}
    out: list[list[Word]] = []
    for w in row.words:
        if out and w.x0 - out[-1][-1].x1 <= gap:
            out[-1].append(w)
        else:
            out.append([w])
    return [(ws[0].x0, ws[-1].x1, " ".join(mask.get(x.id, x.text) for x in ws)) for ws in out]


def column_headers(page: Page, row: Row, mask: dict[str, str] | None = None, look_up: float = 45.0) -> dict[str, str]:
    """For a row made only of numbers (a table body), name each number by the header text above it.

    Grid tables print `pH  P  K  Mg  CEC` on one or two header lines and the values
    on the line below; on their own row the numbers have no names. Each number gets
    the header phrases whose horizontal span covers it, nearest line first.
    """
    if len(row.words) < 2 or not all(w.is_number for w in row.words):
        return {}
    above = [r for r in page.rows if 0 < row.top - r.top <= look_up and not all(w.is_number for w in r.words)]
    if not above:
        return {}
    char = median((w.x1 - w.x0) / max(len(w.text), 1) for w in page.words) or 4.0
    out = {}
    for w in row.words:
        xc = (w.x0 + w.x1) / 2
        names = []
        for r in sorted(above, key=lambda r: -r.top):  # nearest header line first
            for x0, x1, text in _phrases(r, gap=1.6 * char, mask=mask):  # masked words stay masked here too
                if x0 - 3 <= xc <= x1 + 3:
                    names.append(text)
                    break
        if names:
            out[w.id] = " / ".join(names)
    return out
