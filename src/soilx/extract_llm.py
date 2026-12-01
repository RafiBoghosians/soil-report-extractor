"""LLM extractor: the model reads the page layout and points at printed numbers by id.

The model's job is the part rules are bad at: knowing which number belongs to
which property in an unfamiliar layout and language, and telling measurements
apart from advice. Everything a model is bad at (copying digits, units maths,
locations) stays in code.
"""
from __future__ import annotations

import json
import os
import re

from . import redact, tracing
from .catalog import codes_for_prompt
from .layout import Document, layout_text
from .llm import DEFAULT_MODEL, Usage, complete_json
from .schema import Recommendation, ReportInfo
from .validate import Candidate, _number_at, build_amount, build_measurement

# Mask personal data before every model call (redact.py). On by default; a remote
# model endpoint refuses unmasked text (llm.py), so turning it off only works locally.
REDACT = os.environ.get("SOILX_REDACT", "1") != "0"

SYSTEM = f"""You extract data from one page of a soil laboratory report. Reports come from many labs, countries and languages.

The page is given as layout text: columns are kept aligned, so a value belongs to the label on the same line or to the column header above it.
Every printed number is followed by its id in braces, for example 8,24{{p1w52}}. To give a number, return its id (p1w52). Never retype a number.

Return JSON with three parts.

measurements: one entry per result the lab reports for THIS soil sample (measured or calculated), including texture, pH, ratios, saturations, biology and water retention values.
- name: the property name as printed, with its element or oxide if printed, e.g. "Potassio sc. K" or "Phosphate (P2O5)".
- code: the best matching code from the list below, or null if none fits.
- value: id of the result number.
- unit: the unit of that result as printed on the line or in its column header, e.g. "ppm", "kg K/ha", "%", "meq/100g", "lb/A". null if it has none.
- low, high: ids of the lab's target, optimum or normal range for this result if printed on the same line. For "> 6,4" give low only; for "< 1,0" give high only.
- method: the analysis method if printed for this result, else null.
Do not include: fertilizer or lime recommendations, dates, addresses, phone and client numbers, sample or report numbers, page numbers, chart axis or scale labels, or numbers in general advice sentences.

recommendations: amounts the lab advises applying (fertilizer, lime, organic matter). One entry per recommendation table and crop.
- type: "soil_based", "crop_based" or "unspecified".
- crop, cultivar: if given. period: e.g. "annual" or "4 years" if stated. assumed_yield: id of the assumed yield number if printed for that crop, else null.
- amounts: nutrient as printed (e.g. "K2O", "Nitrogen (N)", "Limestone"), value = id of the amount, or the word "NONE" when the lab prints none/nessuno/0 in words; unit as printed. Skip nutrients with no amount printed.

report: laboratory name, report id, sample id, sampled_on and reported_on as YYYY-MM-DD, depth_from_cm and depth_to_cm. Only what is printed on this page, else null. European labs write dates DD/MM/YYYY, US labs MM/DD/YYYY.

Codes:
{codes_for_prompt()}
"""

_ID = {"type": ["string", "null"]}
_STR = {"type": ["string", "null"]}

SCHEMA = {
    "type": "object",
    "properties": {
        "measurements": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "code": _STR, "value": {"type": "string"}, "unit": _STR,
            "low": _ID, "high": _ID, "method": _STR,
        }, "required": ["name", "code", "value", "unit", "low", "high", "method"]}},
        "recommendations": {"type": "array", "items": {"type": "object", "properties": {
            "type": {"type": "string", "enum": ["soil_based", "crop_based", "unspecified"]},
            "crop": _STR, "cultivar": _STR, "period": _STR, "assumed_yield": _ID,
            "amounts": {"type": "array", "items": {"type": "object", "properties": {
                "nutrient": {"type": "string"}, "value": {"type": "string"}, "unit": _STR,
            }, "required": ["nutrient", "value", "unit"]}},
        }, "required": ["type", "crop", "cultivar", "period", "assumed_yield", "amounts"]}},
        "report": {"type": "object", "properties": {
            "laboratory": _STR, "report_id": _STR, "sample": _STR, "sampled_on": _STR, "reported_on": _STR,
            "depth_from_cm": {"type": ["number", "null"]}, "depth_to_cm": {"type": ["number", "null"]},
        }},
    },
    "required": ["measurements", "recommendations", "report"],
}


_ID_RE = re.compile(r"\{?\b(p\d+w\d+)\b\}?")


def _ref(doc: Document, s: str | None) -> tuple[str | None, str | None, bool]:
    """Read a model reference such as `p1w52`, `{p1w52}` or `8,24{p1w52}`.

    Returns (word_id, typed_text, consistent). A reference is inconsistent when the
    model typed a number that is not the number at that id: the id was made up.
    """
    if not s:
        return None, None, True
    s = s.strip()
    m = _ID_RE.search(s)
    typed = _ID_RE.sub("", s).strip() or None
    if not m:
        return None, typed, True
    wid = m.group(1)
    w = doc.word(wid)
    if w is None:
        return None, typed, False
    if typed and typed.replace(" ", "") != w.text.replace(" ", ""):
        return wid, typed, False
    return wid, typed, True


CHUNK_LINES = 40
CHUNK_OVERLAP = 4


def _chunks(text: str) -> list[str]:
    """Long pages go to the model in overlapping parts, so no answer hits the output limit.

    A 43-result Eurofins page in one call ran past 4,096 output tokens and the whole
    page was lost. Values seen in two parts are merged later by position.
    """
    lines = text.split("\n")
    if len(lines) <= CHUNK_LINES + 10:
        return [text]
    out, start = [], 0
    while start < len(lines):
        out.append("\n".join(lines[start:start + CHUNK_LINES]))
        if start + CHUNK_LINES >= len(lines):
            break
        start += CHUNK_LINES - CHUNK_OVERLAP
    return out


def _salvage(text: str) -> dict:
    """Keep every complete entry of a cut-off JSON answer instead of losing the page."""
    dec = json.JSONDecoder()
    out: dict = {"measurements": [], "recommendations": [], "report": {}}
    for key in ("measurements", "recommendations"):
        i = text.find(f'"{key}"')
        if i < 0:
            continue
        i = text.find("[", i)
        while i >= 0:
            i += 1
            while i < len(text) and text[i] in " \n\r\t,":
                i += 1
            if i >= len(text) or text[i] != "{":
                break
            try:
                obj, end = dec.raw_decode(text, i)
            except json.JSONDecodeError:
                break
            out[key].append(obj)
            i = end - 1
    return out


def extract(doc: Document, model: str = DEFAULT_MODEL, vision: bool = False, usage: Usage | None = None):
    with tracing.span("extract.llm", gen_ai__request__model=model, soilx__vision=vision) as root:
        measurements, recommendations, report = [], [], ReportInfo()
        seen_values: set[str] = set()
        seen_amounts: set[str] = set()
        with tracing.span("redact", soilx__enabled=REDACT) as sp:
            mask = redact.find(doc) if REDACT else {}
            tracing.set_attrs(sp, soilx__masked_words=len(mask),
                              **{f"soilx__masked__{t.strip('[]').lower()}": list(mask.values()).count(t) for t in redact.TOKENS})
        for page in doc.pages:
            text = layout_text(page, mask=mask)
            if not text.strip():
                continue
            image = None
            if vision and page.image is not None:
                image = redact.mask_image(page.image, page, mask) if REDACT else page.image
            parts = _chunks(text)
            with tracing.span("llm.page", soilx__page=page.number, soilx__chunks=len(parts)) as sp:
                before = len(measurements)
                for k, part in enumerate(parts):
                    where = f"Page {page.number} of {len(doc.pages)}" + (f", part {k + 1} of {len(parts)}" if len(parts) > 1 else "")
                    out = complete_json(SYSTEM, f"{where}.\n\n{part}", SCHEMA, model=model,
                                        image=image, usage=usage, redacted=REDACT)
                    if "_unparsed" in out:
                        out = _salvage(out["_unparsed"])
                        tracing.set_attrs(sp, soilx__salvaged_output=True)
                    _collect(doc, page.number, out, measurements, recommendations, report, seen_values, seen_amounts)
                tracing.set_attrs(sp, soilx__measurements=len(measurements) - before)
        tracing.set_attrs(root, soilx__measurements=len(measurements),
                          soilx__advised_amounts=sum(len(r.amounts) for r in recommendations))
        return measurements, recommendations, report


def _collect(doc, page_no, out, measurements, recommendations, report, seen_values, seen_amounts):
    for m in out.get("measurements") or []:
        vid, vtyped, vok = _ref(doc, m.get("value"))
        if vid and vok and vid in seen_values:
            continue  # same printed value from an overlapping part
        lid, _, lok = _ref(doc, m.get("low"))
        hid, _, hok = _ref(doc, m.get("high"))
        method = m.get("method")
        if method:
            method = _ID_RE.sub("", method).strip() or None
        c = Candidate(
            name=m.get("name") or "", code=m.get("code"), unit=m.get("unit"), method=method,
            value_id=vid if vok else None, value_text=None if (vid and vok) else vtyped,
            low_id=lid if lok else None, high_id=hid if hok else None,
        )
        if not c.name:
            continue
        meas = build_measurement(doc, c, page_hint=page_no)
        if not vok:
            meas.issues.append("model_reference_did_not_match_page")
            meas.status = "needs_review"
        if not (lok and hok):
            # an invented target range is dropped, the value itself can still be right
            meas.issues.append("target_range_reference_invented")
        if vid and vok:
            seen_values.add(vid)
        measurements.append(meas)
    for r in out.get("recommendations") or []:
        rec = Recommendation(
            recommendation_type=r.get("type") or "unspecified", crop=r.get("crop"),
            cultivar=r.get("cultivar"), period=r.get("period"), pages=[page_no],
        )
        yid, _, yok = _ref(doc, r.get("assumed_yield"))
        if yid and yok:
            rec.assumed_yield = _number_at(doc, yid)[1]
        for a in r.get("amounts") or []:
            aid, atyped, aok = _ref(doc, a.get("value"))
            if aid and not aok:
                continue  # invented reference: no amount rather than a wrong one
            if aid and aid in seen_amounts:
                continue
            amt = build_amount(doc, a.get("nutrient") or "", aid, a.get("unit"), None if aid else atyped)
            if amt.amount is not None:
                rec.amounts.append(amt)
                if aid:
                    seen_amounts.add(aid)
        if rec.amounts:
            recommendations.append(rec)
    rep = out.get("report") or {}
    for key, v in rep.items():
        if isinstance(v, str) and "[" in v and any(t in v for t in redact.TOKENS):
            continue  # the model copied a mask token: that field is about a person, not the lab
        if isinstance(v, str):
            v = _ID_RE.sub("", v).strip() or None  # the model copies word ids too: "99002{p1w2}" -> "99002"
        if v not in (None, "") and getattr(report, key, None) in (None, ""):
            try:
                setattr(report, key, v)
            except Exception:
                pass
