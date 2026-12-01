"""Mask personal data before anything is sent to a model.

Lab reports carry the grower's name, farm, address, phone and client numbers. None of
it is needed to read soil values, so none of it should reach a model, and certainly
not a hosted one. Names have no pattern that works across languages, so this works
from the report's structure instead:

1. Addressee blocks. A label such as "Report for:", "Spett.le", "Your client number"
   or "Klant" opens a block; the words to its right and the rows under it, in the same
   column, are masked until the block ends (a gap, a new label, a reference code).
2. Phone numbers and e-mail addresses, by pattern. On a row with a phone number, the
   words between the label and the number (a contact's name) are masked too.

What is kept on purpose: the lab's own name and address (not personal), report and
sample ids, dates, and every number on a row that is not in a block. The evaluation
checks both sides: personal strings that leak (eval/gold `personal`), and recall,
which falls if a measurement is ever masked.

The output is a map word id -> token ("[PARTY]", "[PHONE]", ...). The document itself
is not changed: provenance still points at the original words.
"""
from __future__ import annotations

import re

from PIL import Image, ImageDraw

from .catalog import _ALIASES, fold, match_name
from .layout import Document, Page, Row, Word

# Labels that open a block about a person or a customer, in the report languages we
# have seen plus Russian and Armenian. Matched on folded text (lower case, no accents).
BLOCK_CUES = (
    "report for", "copy to", "additional copy", "bill to", "send to", "ship to", "attn", "c/o",
    "customer", "client number", "client no", "your client", "grower", "farm name", "owner",
    "spett.le", "spett. le", "committente", "cliente", "azienda agricola", "az.agr", "prelevato da",
    "parcella prelievo", "klant", "opdrachtgever", "teler", "kunde", "auftraggeber", "landwirt",
    "заказчик", "клиент", "хозяйство", "владелец", "адрес",
    "հաճախորդ", "պատվիրատու", "հասցե", "ֆերմեր",
)
# Generic words that open a block only when written as a label ("Name:", "Contact for results:"),
# and not after a word that makes them about the sample ("Sample Name:", "Crop name:").
LABEL_WORDS = ("name", "naam", "nome", "nom", "organization", "organisation", "organizzazione", "contact", "client",
               "address", "indirizzo", "adres", "adresse", "имя", "фио", "организация", "անուն", "կազմակերպություն")
NOT_PERSONAL_BEFORE = ("sample", "crop", "field", "product", "test", "lab", "laboratory", "method", "analysis", "file")
PHONE_CUES = ("tel", "tel.", "t", "phone", "telephone", "telefono", "telefoon", "fax", "mob", "mobile", "cell", "gsm", "тел", "тел.", "հեռ")
TOKENS = ("[PARTY]", "[PHONE]", "[EMAIL]")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONEISH_RE = re.compile(r"^[+(]?[\d()+\-./‐–]+$")
# a phone in North American form needs no label: 540-231-6893, (814)863-0841, 541‐737‐2187
PHONE_FORMAT_RE = re.compile(r"^\(?\d{3}\)?[-.‐–]?\d{3}[-.‐–]\d{4}$")
DECIMAL_RE = re.compile(r"^[<>]?\d+[.,]\d+$")
DATE_RE = re.compile(r"^\d{1,4}[./-]\d{1,2}[./-]\d{1,4}$")
REF_CODE_RE = re.compile(r"^(?=.*\d)(?=.*[A-Za-z])[A-Za-z0-9/-]{5,}$|^\d{6,}/\d+$")  # IT30415, S01-19627, 501557/006515093
MAX_BLOCK_ROWS = 6


def _has_cue(text: str, cues) -> bool:
    t = fold(text)
    return any(re.search(r"(?<!\w)" + re.escape(c) + r"(?!\w)", t) for c in cues)


def _cue_starts(words: list[Word]) -> list[int]:
    """Indexes of the words where a block cue starts (a cue can span up to 4 words)."""
    def has(ws):
        return _has_cue(" ".join(w.text for w in ws), BLOCK_CUES)
    def label(i):  # "Name:", "Contact for results:" -> number of words up to the colon
        if fold(words[i].text).rstrip(":") not in LABEL_WORDS:
            return None
        if i > 0 and fold(words[i - 1].text).rstrip(":") in NOT_PERSONAL_BEFORE:
            return None
        if i > 0:  # a label starts its phrase; "...provided by the client and..." is a sentence
            prev = words[i - 1]
            char = (prev.x1 - prev.x0) / max(len(prev.text), 1)
            if words[i].x0 - prev.x1 < 3 * char:
                return None
        return next((k + 1 for k in range(0, min(3, len(words) - i)) if words[i + k].text.endswith(":")), None)
    out: list[int] = []
    i = 0
    while i < len(words):
        n = next((n for n in (1, 2, 3, 4) if i + n <= len(words) and has(words[i:i + n]) and not has(words[i + 1:i + n])), None)
        n = n or label(i)
        if n is None:
            i += 1
            continue
        out.append(i)
        i += n
    return out


def _cell(row: Row, start: int, gap: float) -> tuple[float, float, list[Word]]:
    """The cell a cue opens: from the start of its phrase to the next wide gap or the next cue.

    Returns its left edge, its right edge (page edge if nothing follows) and the words
    after the label, which are the first line of the block.
    """
    words = row.words
    first = start
    while first > 0 and words[first].x0 - words[first - 1].x1 <= gap:
        first -= 1
    cues = set(_cue_starts(words))
    end = start + 1
    while end < len(words) and end not in cues and words[end].x0 - words[end - 1].x1 <= gap:
        end += 1
    x1 = (words[end - 1].x1 + words[end].x0) / 2 if end < len(words) else float("inf")
    cell = words[start:end]
    label_end = next((i for i, w in enumerate(cell) if w.text.endswith(":")), None)
    if label_end is not None:
        rest = cell[label_end + 1:]
        if not rest and end < len(words) and end not in cues and not words[end].text.endswith(":"):
            # forms print the value far from its label: take the next phrase
            nxt = end + 1
            while nxt < len(words) and nxt not in cues and words[nxt].x0 - words[nxt - 1].x1 <= gap:
                nxt += 1
            rest = words[end:nxt]
            x1 = (words[nxt - 1].x1 + words[nxt].x0) / 2 if nxt < len(words) else float("inf")
    elif _has_cue(cell[0].text, ("spett.le",)):
        rest = cell[1:]
    else:
        rest = []
    return words[first].x0, x1, rest


def _block_words(page: Page, ri: int, start: int, h: float) -> list[Word]:
    row = page.rows[ri]
    x0, x1, out = _cell(row, start, gap=3 * h)
    out = list(out)
    # rows below, in the same column
    prev_top = row.top
    for r in page.rows[ri + 1: ri + 1 + MAX_BLOCK_ROWS]:
        if r.top - prev_top > 3.5 * h:
            break
        inside = [w for w in r.words if w.x0 >= x0 - 2 * h and w.x0 < x1]
        if not inside:
            if any(w.x0 < x1 and w.x1 > x0 for w in r.words):
                break
            continue
        text = " ".join(w.text for w in inside)
        if len(inside) > 6:  # address lines are short; a long line is prose, not part of the block
            break
        if (any(w.text.endswith((":", "#")) for w in r.words) or _cue_starts(inside)
                or (len(inside) == 1 and REF_CODE_RE.match(inside[0].text))):
            break
        if not any(c.isalpha() for c in text) and not any(c.isdigit() for c in text):
            break
        out += inside
        prev_top = r.top
    return out


def _has_phone_cue(words: list[Word]) -> bool:
    """A phone label on the row. A lone "T" counts only before a label or a number ("T sampling:", "T +31")."""
    for i, w in enumerate(words):
        f = fold(w.text).rstrip(":")
        if f in PHONE_CUES and f != "t":
            return True
        if f == "t" and i + 1 < len(words) and (words[i + 1].text.endswith(":") or PHONEISH_RE.match(words[i + 1].text)):
            return True
    return False


def _is_result_row(row: Row) -> bool:
    """A row that starts with an analyte name ("Boron 0.35 0.50 - 1.00"): never masked.

    The name must open the row: "Client: XXX e.g Clay" mentions clay but is not a result.
    """
    lead = []
    for w in row.words[:4]:
        if w.is_number:
            break
        lead.append(w.text)
        f = fold(" ".join(lead))
        if match_name(f) and any(f == a or f.startswith((a + " ", a + "(")) for a, _ in _ALIASES):
            return True
    return False


def _phone_words(row: Row) -> list[Word]:
    """Phone numbers (possibly split over several words) and the contact name before them."""
    words = row.words
    has_cue = _has_phone_cue(words)
    out: list[Word] = []
    i = 0
    while i < len(words):
        j = i
        # dates and reference codes look like digits too, but they end a phone number
        while j < len(words) and PHONEISH_RE.match(words[j].text) and not DATE_RE.match(words[j].text) \
                and not REF_CODE_RE.match(words[j].text):
            j += 1
        run = words[i:j]
        digits = sum(c.isdigit() for w in run for c in w.text)
        # "0.35 0.50 - 1.00" is a value and its range, not a phone number
        decimals = any(DECIMAL_RE.match(w.text) for w in run)
        formatted = any(PHONE_FORMAT_RE.match(w.text) for w in run)
        if run and digits >= 8 and (has_cue or formatted or (run[0].text[0] in "+0(" and not decimals)):
            out += run
            # a contact name between the last label and the number: "T sampling: Anna Smit: 0612…"
            first_label = next((n for n in range(0, i) if words[n].text.endswith(":")), None)
            if first_label is not None:
                out += [w for w in words[first_label + 1:i] if any(c.isalpha() for c in w.text)]
            i = j
        else:
            i = max(j, i + 1)
    return out


def find(doc: Document) -> dict[str, str]:
    """Word id -> mask token for every word that may be personal data."""
    mask: dict[str, str] = {}
    for page in doc.pages:
        if not page.rows:
            continue
        h = sorted(w.h for w in page.words)[len(page.words) // 2]
        found: dict[str, str] = {}
        for ri, row in enumerate(page.rows):
            for w in row.words:
                if EMAIL_RE.search(w.text):
                    found[w.id] = "[EMAIL]"
            for w in _phone_words(row):
                found.setdefault(w.id, "[PHONE]" if any(c.isdigit() for c in w.text) else "[PARTY]")
            # a row can hold two blocks side by side ("REPORT FOR:" ... "COPY TO:")
            for start in _cue_starts(row.words):
                for w in _block_words(page, ri, start, h):
                    found.setdefault(w.id, "[PARTY]")
        # whatever the rules above matched, a result row is never masked: masking must not cost a value
        safe = {w.id for row in page.rows if _is_result_row(row) for w in row.words}
        mask.update({k: v for k, v in found.items() if k not in safe})
    return mask


def mask_image(img: Image.Image, page: Page, mask: dict[str, str]) -> Image.Image:
    """A copy of the page image with a black box over every masked word."""
    out = img.copy()
    d = ImageDraw.Draw(out)
    sx, sy = img.width / page.width, img.height / page.height
    for w in page.words:
        if w.id in mask:
            d.rectangle([w.x0 * sx - 1, w.top * sy - 1, w.x1 * sx + 1, w.bottom * sy + 1], fill="black")
    return out
