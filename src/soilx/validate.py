"""Deterministic checks that turn raw candidates into proposals the backend can trust.

Extractors (rules or LLM) only say *which printed words* hold a value. This
module reads those words, parses the number, normalises the unit, checks the
value against the catalog, merges values repeated across pages, and marks
anything doubtful as `needs_review` with a reason. Nothing here calls a model.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .catalog import CATALOG, fold, match_name
from .layout import Document, Word
from .numbers import _DIMENSIONS, dimension_of, normalise_unit, parse_number, to_canonical
from .schema import Measurement, RecommendedAmount

OXIDES = ("P2O5", "K2O", "MgO", "CaO", "Na2O", "SO3")


@dataclass
class Candidate:
    """What an extractor proposes: a name and the ids of the words that hold the numbers."""
    name: str
    value_id: str | None
    unit: str | None = None
    code: str | None = None
    low_id: str | None = None
    high_id: str | None = None
    method: str | None = None
    value_text: str | None = None  # used only when the extractor could not point at a word


def convert(value: float, unit: str, code: str | None) -> tuple[float, str, str] | None:
    """Convert to the canonical unit, preferring the dimensions the analyte allows."""
    key = unit.lower().replace(" ", "")
    allowed = list(CATALOG[code].ranges) if code in CATALOG else []
    order = allowed + [d for d in _DIMENSIONS if d not in allowed]
    for dim in order:
        canon, table = _DIMENSIONS[dim]
        for k, f in table.items():
            if k.lower().replace(" ", "") == key:
                return round(value * f, 6), canon, dim
    return None


def expressed_as(name: str, unit: str | None) -> str | None:
    hay = f"{name} {unit or ''}".replace("₂", "2").replace("₅", "5").replace("₃", "3")
    hay = re.sub(r"\(\s*([A-Za-z]{1,2})\s*(\d)\s*([A-Za-z]{0,2})\s*(\d?)\s*\)", r"(\1\2\3\4)", hay)
    compact = hay.replace(" ", "")
    for ox in OXIDES:
        if ox.lower() in compact.lower():
            return ox
    # agronomic convention: "phosphate" and "potash" are reported as P2O5 and K2O
    # (also rescues OCR that mangles the subscripts, e.g. "Phosphate (P,0;)")
    low = fold(name)
    if "phosphate" in low:
        return "P2O5"
    if "potash" in low:
        return "K2O"
    return None


def _operator_for(doc: Document, w: Word) -> str | None:
    if w.text[:1] in "<≤":
        return "<"
    if w.text[:1] in ">≥":
        return ">"
    row = doc.row_of(w.id)
    if row:
        i = row.words.index(w)
        if i > 0 and row.words[i - 1].text in ("<", "≤", ">", "≥") and w.x0 - row.words[i - 1].x1 < 12:
            return "<" if row.words[i - 1].text in ("<", "≤") else ">"
    return None


def _find_word(doc: Document, page: int | None, text: str | None) -> Word | None:
    if not text:
        return None
    t = text.strip()
    for p in doc.pages:
        if page and p.number != page:
            continue
        for w in p.words:
            if w.text == t:
                return w
    return None


def _count_words(doc: Document, page: int, text: str) -> int:
    return sum(w.text == text for w in doc.pages[page - 1].words)


def _number_at(doc: Document, wid: str | None) -> tuple[Word | None, float | None]:
    if not wid:
        return None, None
    w = doc.word(wid.strip("{} "))
    if not w:
        return None, None
    _, v = parse_number(w.text, doc.decimal_separator)
    return w, v


def build_measurement(doc: Document, c: Candidate, page_hint: int | None = None) -> Measurement:
    issues: list[str] = []
    w, value = _number_at(doc, c.value_id)
    if w is None and c.value_text:
        w = _find_word(doc, page_hint, c.value_text)
        _, value = parse_number(w.text, doc.decimal_separator) if w else (None, None)
        if w:
            issues.append("value_located_by_text")
            if _count_words(doc, w.page, w.text) > 1:
                # printed more than once on the page: the location (and its row) may be the wrong one
                issues.append("ambiguous_value_location")
    if w is None or value is None:
        issues.append("value_not_grounded")

    unit, _form = normalise_unit(c.unit)
    code = match_name(c.name) or (c.code if c.code in CATALOG else None)
    if c.code in CATALOG and code != c.code:
        # the printed name and the model disagree; keep the name-based code, flag it
        if match_name(c.name) is None:
            code = c.code
        elif c.code.split("_")[0] == (code or "").split("_")[0]:
            issues.append(f"code_family_disagreement:{c.code}")  # e.g. K available vs exchangeable
        else:
            issues.append(f"code_disagreement:{c.code}")
    if code is None:
        issues.append("unknown_analyte")

    row = doc.row_of(w.id) if w else None
    m = Measurement(
        name=c.name.strip(),
        analyte_code=code,
        value=value,
        printed_value=w.text if w else c.value_text,
        operator=_operator_for(doc, w) if w else None,
        unit=unit or None,
        expressed_as=expressed_as(c.name, c.unit),
        method=c.method or None,
        page=w.page if w else page_hint,
        bbox=w.bbox if w else None,
        printed_text=row.text if row else None,
    )
    if m.printed_value and m.operator and m.printed_value[:1] not in "<>≤≥":
        m.printed_value = f"{m.operator} {m.printed_value}"

    # target range: only numbers printed on the value's own row count
    lw, lo = _number_at(doc, c.low_id)
    hw, hi = _number_at(doc, c.high_id)
    if w is not None and ((lw is not None and lw.id == w.id) or (hw is not None and hw.id == w.id)):
        # a range that points at the value itself ("1.7 to 1.7") is not a printed range
        lo = hi = lw = hw = None
        issues.append("target_range_reference_invented")
    if row is not None:
        ids = {x.id for x in row.words}
        if lw is not None and lw.id not in ids:
            lo = None
            issues.append("target_range_not_on_row")
        if hw is not None and hw.id not in ids:
            hi = None
            if "target_range_not_on_row" not in issues:
                issues.append("target_range_not_on_row")
    m.target_low, m.target_high = lo, hi
    if lo is not None and hi is not None and lo > hi:
        issues.append("target_range_inverted")

    # flags printed on the row
    if row:
        rt = fold(row.text)
        if re.search(r"\bind\)", rt) or "indicative" in rt:
            m.indicative = True
        if row.words and row.words[-1].text == "Q" and len(row.words) > 3:
            m.accredited = True

    # units and plausibility
    if value is not None:
        if unit:
            conv = convert(value, unit, code)
            if conv is None:
                issues.append(f"unknown_unit:{unit}")
            else:
                nv, nu, dim = conv
                m.normalized_value, m.normalized_unit = nv, nu
                if code in CATALOG:
                    rng = CATALOG[code].ranges.get(dim)
                    if rng is None:
                        issues.append(f"unit_not_expected_for_analyte:{unit}")
                    elif not (rng[0] <= nv <= rng[1]):
                        issues.append("value_out_of_plausible_range")
        else:
            if code in CATALOG and "none" not in CATALOG[code].ranges:
                issues.append("unit_missing")
            m.normalized_value, m.normalized_unit = value, ""
            if code in CATALOG and "none" in CATALOG[code].ranges:
                lo_, hi_ = CATALOG[code].ranges["none"]
                if not lo_ <= value <= hi_:
                    issues.append("value_out_of_plausible_range")
        if unit and row and fold(unit.split("/")[0]) not in fold(row.text).replace(" ", "") and len(unit) > 1:
            # the unit is not printed on the value's row; often fine (column header), worth a look
            if not _unit_in_column_header(doc, w, unit):
                issues.append("unit_not_on_row")

    m.issues = issues
    m.status = "needs_review" if _blocking(issues) else "proposed"
    return m


def _unit_in_column_header(doc: Document, w: Word, unit: str) -> bool:
    page = doc.pages[w.page - 1]
    u = fold(unit).replace(" ", "")
    for row in page.rows:
        if row.top >= w.top or w.top - row.top > 120:
            continue
        for x in row.words:
            if abs(x.x0 - w.x0) < 40 and u[:3] in fold(x.text).replace(" ", ""):
                return True
    return False


_SOFT = ("unit_not_on_row", "value_located_by_text", "code_family_disagreement", "target_range_reference_invented",
         "target_range_not_on_row")


def _blocking(issues: list[str]) -> bool:
    return any(not i.startswith(_SOFT) for i in issues)


def merge_repeats(ms: list[Measurement]) -> list[Measurement]:
    """One record per reported quantity; the other pages that print it go to repeated_pages."""
    out: list[Measurement] = []
    seen: dict[tuple, Measurement] = {}
    for m in ms:
        key = (m.analyte_code or fold(m.name), m.expressed_as, m.normalized_unit, m.normalized_value, m.operator)
        if m.value is not None and key in seen:
            first = seen[key]
            if m.page and m.page != first.page and m.page not in first.repeated_pages:
                first.repeated_pages.append(m.page)
            for f in ("target_low", "target_high", "method"):
                if getattr(first, f) is None and getattr(m, f) is not None:
                    setattr(first, f, getattr(m, f))
            first.accredited = first.accredited or m.accredited
            first.indicative = first.indicative or m.indicative
            continue
        seen[key] = m
        out.append(m)

    # same quantity, same unit, different values: someone has to look
    groups: dict[tuple, list[Measurement]] = {}
    for m in out:
        if m.analyte_code and m.value is not None:
            groups.setdefault((m.analyte_code, m.expressed_as, m.normalized_unit), []).append(m)
    for g in groups.values():
        if len(g) > 1:
            for m in g:
                m.issues.append("conflicting_values_for_same_quantity")
                m.status = "needs_review"
    return out


def build_amount(doc: Document, nutrient: str, value_id: str | None, unit: str | None, value_text: str | None = None) -> RecommendedAmount:
    w, v = _number_at(doc, value_id)
    printed = w.text if w else value_text
    if w is None and value_text and fold(value_text) in ("none", "nessuno", "geen", "aucun", "keine", "0"):
        v = 0.0
    u, _ = normalise_unit(unit)
    kg = None
    if v is not None:
        if not u:
            kg = v
        elif dimension_of(u) == "per_area":
            kg = round(to_canonical(v, u)[0], 2)
    return RecommendedAmount(
        nutrient=nutrient.strip(), printed_amount=printed, amount=v, unit=u or None, kg_per_ha=kg,
        page=w.page if w else None, bbox=w.bbox if w else None,
    )
