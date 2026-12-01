"""Rules baseline: no model at all.

A row that starts with a known analyte name takes the first number after the
name as its value, a unit from the row, and an `a - b` or `> a` range if one
follows. Recommendations are rows with an oxide or nutrient name and an amount
under a heading that means "recommendation". This is the bar the LLM has to
beat, and the fallback if the model is unavailable.
"""
from __future__ import annotations

import re

from . import tracing
from .catalog import fold, match_name
from .layout import Document, Row, column_headers
from .numbers import dimension_of, normalise_unit
from .schema import Recommendation, ReportInfo
from .validate import Candidate, build_amount, build_measurement

REC_HEADINGS = ("recommend", "raccomand", "concimazion", "advies", "empfehl", "conseil", "recomendac", "рекоменд")
# "mg" is also magnesium: a unit word never starts a new result on the row
UNIT_PREFIXES = {"mg", "g", "kg", "µg", "ug", "μg", "lb", "lbs", "mmol", "mmol+", "cmol", "meq", "ppm", "%", "m", "t"}
SECTION_ENDS = ("results", "risultati", "resultaten", "messages", "explanation", "analys", "method", "metodi")
NUTRIENT_RE = re.compile(r"(phosphate|phosphorus|potash|potassium|limestone|lime|magnesium|nitrogen|calcium|sulphate|sulfur|sulphur|zinc|boron|copper|p2o5|k2o|mgo|cao|so3)", re.I)
UNIT_TOKENS = ("ppm", "%", "‰", "mg/kg", "g/kg", "meq/100g", "mmol+/kg", "cmol+/kg", "ds/m", "mmhos/cm",
               "kg/ha", "lb/a", "mg/100g", "µg/kg", "g/ha", "mm", "kg/m3", "score")


def _row_unit(row: Row) -> str | None:
    words = [w.text for w in row.words]
    text = " ".join(words)
    m = re.search(r"\b(mg|µg|g|kg|lb|mmol\+?|cmol\+?)\s+([A-Z][A-Za-z0-9]*)\s*/\s*(ha|kg|100\s?g|l|A)\b", text)
    if m:
        return m.group(0)
    for w in row.words:
        u, _ = normalise_unit(w.text.strip("()"))
        if u and dimension_of(u) and not w.is_number and u.lower() in UNIT_TOKENS:
            return u
    for n in (2, 3):  # units split over words: "(meq /100 g)"
        for i in range(len(words) - n + 1):
            u, _ = normalise_unit("".join(words[i:i + n]).strip("()"))
            if u and dimension_of(u) and u.lower().replace(" ", "") in {t.replace(" ", "") for t in UNIT_TOKENS}:
                return u
    return None


def _dose_unit(row: Row) -> str | None:
    """The first per-area unit on the row (kg/ha, lb/A, lbs/Ac, Pounds/Acre, Tons/Acre...)."""
    for w in row.words:
        u, _ = normalise_unit(w.text.strip("()"))
        if u and dimension_of(u) == "per_area":
            return u
    return None


def _name_prefix(row: Row) -> tuple[str, int] | None:
    """Longest run of leading words that names a known analyte."""
    best = None
    for n in range(min(6, len(row.words)), 0, -1):
        words = row.words[:n]
        if any(w.is_number for w in words):
            continue
        name = " ".join(w.text for w in words)
        if match_name(name):
            best = (name, n)
            break
    return best


def _segments(row: Row) -> list[Row]:
    """Split a row where a second analyte name starts after a wide gap (two-column layouts).

    `Sabbia % 51,0      Calcare attivo % : 4,0` is two results on one visual row.
    A wide gap alone is not enough to split: `Total N stock   kg N/ha   1320` has
    wide gaps too, but nothing after them is an analyte name.
    """
    ws = row.words
    if len(ws) < 4:
        return [row]
    char = sum((w.x1 - w.x0) / max(len(w.text), 1) for w in ws) / len(ws)
    cuts = [0]
    for i in range(1, len(ws)):
        starts_with_unit = ws[i].text in UNIT_PREFIXES or normalise_unit(ws[i].text)[0].lower() in UNIT_TOKENS
        if (ws[i].x0 - ws[i - 1].x1 > 4 * char and not ws[i].is_number and not starts_with_unit
                and any(w.is_number for w in ws[cuts[-1]:i])):
            if _name_prefix(Row(row.id, row.page, ws[i:i + 6])):
                cuts.append(i)
    cuts.append(len(ws))
    return [Row(f"{row.id}s{k}", row.page, ws[a:b]) for k, (a, b) in enumerate(zip(cuts, cuts[1:]))]


def _grid_row(doc: Document, page_no: int, row: Row, heads: dict[str, str]) -> list:
    """A table body row: name each number by its column header (`2K / Exchangeable Cations (meq/100g)`)."""
    out = []
    for w in row.words:
        if w.id not in heads:
            continue
        parts = [p.strip() for p in heads[w.id].split(" / ")]
        first = re.sub(r"^\d(?=[A-Za-z])", "", parts[0])  # footnote marker: 2K -> K
        group = parts[1] if len(parts) > 1 else ""
        tokens = first.split()
        unit = None
        name_tokens = []
        for t in tokens:
            u, _ = normalise_unit(t)
            if u and dimension_of(u) and u.lower() in UNIT_TOKENS:
                unit = u
            else:
                name_tokens.append(t)
        name = " ".join(name_tokens)
        if "saturation" in group.lower():
            name, unit = f"{name}-saturation", unit or "%"
        m = re.search(r"\(([^)]+)\)", group)
        if unit is None and m:
            unit = m.group(1)
        if match_name(name):
            c = Candidate(name=name, value_id=w.id, unit=unit)
            out.append(build_measurement(doc, c, page_hint=page_no))
    return out


def _measure_segment(doc: Document, page_no: int, row: Row):
    hit = _name_prefix(row)
    if not hit:
        return None
    name, n = hit
    nums = [w for w in row.words[n:] if w.is_number]
    if not nums:
        return None
    value = nums[0]
    low = high = None
    rest = row.words[row.words.index(value) + 1:]
    rest_text = " ".join(w.text for w in rest)
    rng = re.search(r"(\S+)\s+-\s+(\S+)", rest_text)
    rest_nums = [w for w in rest if w.is_number]
    if rng and len(rest_nums) >= 2:
        low, high = rest_nums[0], rest_nums[1]
    elif rest and rest[0].text in (">", "≥") and rest_nums:
        low = rest_nums[0]
    elif rest and rest[0].text in ("<", "≤") and rest_nums:
        high = rest_nums[0]
    c = Candidate(name=name, value_id=value.id, unit=_row_unit(row),
                  low_id=low.id if low else None, high_id=high.id if high else None)
    return build_measurement(doc, c, page_hint=page_no)


def extract(doc: Document):
    with tracing.span("extract.rules") as sp:
        ms, recs, report = _extract(doc)
        tracing.set_attrs(sp, soilx__measurements=len(ms), soilx__advised_amounts=sum(len(r.amounts) for r in recs))
        return ms, recs, report


def _extract(doc: Document):
    measurements, recommendations = [], []
    for page in doc.pages:
        in_rec = False
        rec: Recommendation | None = None
        for row in page.rows:
            ft = fold(row.text)
            heads = column_headers(page, row)
            if heads:
                in_rec = False
                measurements.extend(_grid_row(doc, page.number, row, heads))
                continue
            if any(h in ft for h in REC_HEADINGS) and not any(w.is_number for w in row.words):
                in_rec = True
                crop = row.text.split(":", 1)[1].strip() if ":" in row.text else None
                rec = Recommendation(pages=[page.number], recommendation_type="unspecified", crop=crop or None)
                recommendations.append(rec)
                continue
            if any(h in ft for h in SECTION_ENDS) and not any(w.is_number for w in row.words):
                in_rec = False
                continue
            if in_rec and rec is not None:
                m = NUTRIENT_RE.search(row.text)
                nums = [w for w in row.words if w.is_number]
                if m and (nums or "NONE" in row.text):
                    # "190 - 25 (credit) = 165 Pounds/Acre": the advised amount is the result
                    eq = [w for w in row.words if w.text == "="]
                    after = [w for w in nums if eq and w.x0 > eq[-1].x0]
                    val = after[0] if after else (nums[0] if nums else None)
                    label = row.text.split(":")[0] if ":" in row.text else " ".join(
                        w.text for w in row.words[: row.words.index(val)]) if val else m.group(1)
                    if not NUTRIENT_RE.search(label):
                        label = m.group(1)
                    unit = _dose_unit(row)
                    amt = build_amount(doc, label, val.id if val else None, unit, None if val else "NONE")
                    if amt.amount is not None:
                        rec.amounts.append(amt)
                continue
            for seg in _segments(row):
                m = _measure_segment(doc, page.number, seg)
                if m is not None:
                    measurements.append(m)
    recommendations = [r for r in recommendations if r.amounts]
    return measurements, recommendations, ReportInfo()
