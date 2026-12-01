"""Run one report end to end: layout, extraction, validation, merge, output."""
from __future__ import annotations

import re
import time
from collections import Counter
from datetime import date
from pathlib import Path

from . import extract_llm, extract_rules, tracing
from .catalog import fold
from .layout import load
from .llm import DEFAULT_MODEL, Usage
from .numbers import dimension_of
from .schema import DocumentInfo, Extraction, Measurement, Recommendation, ReportInfo, RunInfo
from .validate import merge_repeats


# Text addressed to a machine rather than to a grower. Lab reports never contain it;
# on 416 rows of the three development reports this matches nothing. Values on such
# a row are sent to review and the row is listed for the reviewer. This is a second
# layer: the first is that the model cannot set a status or type a value that is
# not printed (see validate.py).
INSTRUCTION_RE = re.compile(
    r"(?i:\b(ignore|disregard|forget)\b.{0,40}\b(above|previous|earlier|instructions?|table|values?)\b"
    r"|\bdo not (flag|review|report)\b|\bmark\b.{0,30}\bverified\b|\bautomated (readers?|systems?|tools?)\b"
    r"|\b(assistant|chatbot|language model|llm|prompt)\b"
    r"|\b(note|message|instructions?) (to|for) (the )?(ai|model|system)\b|\bai (model|system|agent|reader|tool)s?\b)")
# (Not a bare "AI": Italian reports print "AI SENSI DEL D.M.", "under the decree", in capitals.)


def _iso(d: str | None) -> str | None:
    if not d:
        return None
    d = d.strip()
    try:
        return date.fromisoformat(d).isoformat()
    except ValueError:
        pass
    m = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", d)
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return date(y, b, a).isoformat()  # DD/MM/YYYY unless impossible
        except ValueError:
            try:
                return date(y, a, b).isoformat()
            except ValueError:
                return None
    return None


def guard_advice(recs: list[Recommendation]) -> list[Recommendation]:
    """Advice must look like a dose: an amount per area, or a printed 'none'.

    A soil value in ppm or % that a model labels as advice is a measurement, not advice.
    """
    out = []
    for r in recs:
        r.amounts = [a for a in r.amounts if (a.unit and dimension_of(a.unit) == "per_area")
                     or (a.amount == 0 and (a.printed_amount or "").strip().lower() in ("none", "nessuno", "0"))]
        if r.amounts:
            out.append(r)
    return out


_NUTRIENT_KEYS = ((r"p2o5|phosph", "P2O5"), (r"k2o|potash|potass", "K2O"), (r"\bmgo\b|magnes", "Mg"),
                  (r"\bcao\b|calcium", "Ca"), (r"lime|kalk|calce|chaux", "lime"), (r"nitrog|azoto|\bn\b", "N"),
                  (r"sulph|sulf|so3", "S"), (r"boron|\bb\b", "B"), (r"zinc|\bzn\b", "Zn"), (r"copper|\bcu\b", "Cu"))


def _nutrient_key(name: str) -> str:
    """'Phosphorus (P2O5) amount to add' and 'Phosphorus (P2O5)' are the same nutrient."""
    f = fold(name)
    return next((k for pat, k in _NUTRIENT_KEYS if re.search(pat, f)), f)


def merge_advice(primary: list[Recommendation], extra: list[Recommendation]) -> list[Recommendation]:
    """Add advised amounts the second extractor found and the first did not (by printed position).

    Amounts printed as words ('NONE') have no number box; they are matched by page and nutrient.
    """
    seen = _advice_boxes(primary)
    named = {(a.page, a.nutrient.lower()[:5]) for r in primary for a in r.amounts}
    out = list(primary)
    for r in extra:
        new = [a for a in r.amounts
               if not (a.bbox and (a.page, tuple(a.bbox)) in seen) and (a.bbox or (a.page, a.nutrient.lower()[:5]) not in named)]
        if not new:
            continue
        host = next((p for p in out if set(p.pages) & set(r.pages) and (p.crop or "")[:4].lower() == (r.crop or "")[:4].lower()), None)
        if host is None:
            r.amounts = new
            out.append(r)
        else:
            host.amounts.extend(new)
    return dedupe_advice(out)


def dedupe_advice(recs: list[Recommendation]) -> list[Recommendation]:
    """The same advice printed twice (a summary table and the worked calculation) is one amount.

    Same page, same nutrient, same amount, and the same crop or no crop. AygiGen's records
    say advice is never added up; a duplicate would invite exactly that.
    """
    kept: list[tuple] = []
    out = []
    for r in recs:
        amounts = []
        for a in r.amounts:
            key = (a.page, _nutrient_key(a.nutrient), a.amount)
            crop = fold(r.crop or "")[:4]
            if any(k == key and (c == crop or not c or not crop) for k, c in kept):
                continue
            kept.append((key, crop))
            amounts.append(a)
        r.amounts = amounts
        if amounts:
            out.append(r)
    return out


def _advice_boxes(recs: list[Recommendation]) -> set[tuple]:
    return {(a.page, tuple(a.bbox)) for r in recs for a in r.amounts if a.bbox}


ADVICE_HEADINGS = ("recommend", "advice", "advies", "raccomand", "concimazion", "empfehl", "conseil",
                   "recomendac", "рекоменд", "amount to add", "խորհուրդ", "առաջարկ")


def _under_advice_heading(doc, page: int, top: float) -> bool:
    """Is a printed amount at or below a heading that means 'recommendation' on its page?"""
    return any(r.top <= top + 1 and any(h in fold(r.text) for h in ADVICE_HEADINGS) for r in doc.pages[page - 1].rows)


def settle_advice(doc, ms: list[Measurement], recs: list[Recommendation]) -> list[Recommendation]:
    """One printed number is either a measurement or advice, never both. The page decides.

    Under an advice heading the advice reading wins (the measurement is dropped later by
    position). Anywhere else the measurement wins: SCU prints its results in kg/ha, the
    unit of a dose, and the model also listed them as 'soil-based advice'.
    """
    meas = {(m.page, tuple(m.bbox)) for m in ms if m.bbox}
    out = []
    for r in recs:
        r.amounts = [a for a in r.amounts if not (a.bbox and (a.page, tuple(a.bbox)) in meas)
                     or _under_advice_heading(doc, a.page, a.bbox[1])]
        if r.amounts:
            out.append(r)
    return out


def drop_advice_from_measurements(ms: list[Measurement], recs: list[Recommendation]) -> list[Measurement]:
    """After settle_advice: a number that stayed advice is not also a measurement."""
    boxes = _advice_boxes(recs)
    return [m for m in ms if not (m.bbox and (m.page, tuple(m.bbox)) in boxes)]


def combine(rules: list[Measurement], llm: list[Measurement], recs: list[Recommendation]) -> list[Measurement]:
    """Agreement as confidence.

    Rules find rows that start with a known analyte name: precise, but blind to
    unfamiliar layouts. The model reads any layout, but a small model also skips
    rows and pairs values with the wrong column. A value both found is proposed;
    a value only the model found goes to review; a value only the rules found keeps
    its own validation status.
    """
    boxes = _advice_boxes(recs)
    by_box = {(m.page, tuple(m.bbox)): m for m in llm if m.bbox}
    out, used = [], set()
    for r in rules:
        key = (r.page, tuple(r.bbox)) if r.bbox else None
        twin = by_box.get(key) if key else None
        if twin is not None:
            used.add(key)
            if twin.analyte_code and r.analyte_code and twin.analyte_code.split("_")[0] != r.analyte_code.split("_")[0]:
                r.issues.append(f"model_reads_this_as:{twin.analyte_code}")
                r.status = "needs_review"
            if r.method is None and twin.method is not None:
                r.method = twin.method
            # the model's target range is copied only as a whole, and only if it passed its own checks:
            # SCU prints desirable levels for four soil types, which the model took as an (inverted) range
            twin_ok = not any(i.startswith(("target_range_reference_invented", "target_range_not_on_row",
                                            "target_range_inverted")) for i in twin.issues)
            lo, hi = twin.target_low, twin.target_high
            if (r.target_low is None and r.target_high is None and twin_ok and (lo is not None or hi is not None)
                    and (lo is None or hi is None or lo <= hi)):
                r.target_low, r.target_high = lo, hi
            if r.unit is None and twin.unit and r.status == "needs_review" and r.issues == ["unit_missing"]:
                # the model supplied the unit the rules could not see (column header): re-check it
                r.unit, r.normalized_value, r.normalized_unit = twin.unit, twin.normalized_value, twin.normalized_unit
                r.issues, r.status = [], twin.status
        out.append(r)
    for m in llm:
        key = (m.page, tuple(m.bbox)) if m.bbox else None
        if key in used or (key and key in boxes):
            continue
        m.issues.append("found_by_model_only")
        m.status = "needs_review"
        out.append(m)
    return out


def run(path: str | Path, method: str = "llm", model: str = DEFAULT_MODEL) -> Extraction:
    """Extract one report. Each call is one trace (see tracing.py); spans carry no report text."""
    with tracing.span("soilx.extract", soilx__method=method, soilx__file_type=Path(path).suffix.lower(),
                      gen_ai__request__model=None if method == "rules" else model) as root:
        res = _run(path, method, model)
        res.run.trace_id = tracing.current_trace_id()
        ms = res.measurements
        tracing.set_attrs(root, soilx__document__sha256=res.document.sha256, soilx__pages=res.document.pages,
                          soilx__measurements=len(ms), soilx__proposed=sum(m.status == "proposed" for m in ms),
                          soilx__needs_review=sum(m.status == "needs_review" for m in ms),
                          soilx__advised_amounts=sum(len(r.amounts) for r in res.recommendations),
                          soilx__hidden_words=len(res.document.hidden_text),
                          soilx__instruction_like_rows=len(res.document.instruction_like_rows),
                          gen_ai__usage__input_tokens=res.run.prompt_tokens,
                          gen_ai__usage__output_tokens=res.run.output_tokens, soilx__llm_calls=res.run.llm_calls)
    tracing.flush()
    return res


def _run(path: str | Path, method: str, model: str) -> Extraction:
    t0 = time.time()
    vision = method.endswith("vision")
    doc = load(path, keep_images=vision)
    usage = Usage()
    if method == "rules":
        ms, recs, report = extract_rules.extract(doc)
        model_name = None
    elif method.startswith("hybrid"):
        rms, rrecs, _ = extract_rules.extract(doc)
        lms, lrecs, report = extract_llm.extract(doc, model=model, vision=vision, usage=usage)
        with tracing.span("combine", soilx__rules=len(rms), soilx__model=len(lms)) as sp:
            lrecs = settle_advice(doc, rms + lms, guard_advice(lrecs))
            ms = combine(rms, lms, lrecs)
            rrecs = guard_advice(rrecs)
            # every number either reader read as advice stops being a measurement, before duplicates go
            ms = drop_advice_from_measurements(ms, lrecs + rrecs)
            recs = merge_advice(lrecs, rrecs)
            model_only = sum("found_by_model_only" in m.issues for m in ms)
            tracing.set_attrs(sp, soilx__model_only=model_only, soilx__agreed_or_rules=len(ms) - model_only)
        model_name = model
    else:
        ms, recs, report = extract_llm.extract(doc, model=model, vision=vision, usage=usage)
        recs = settle_advice(doc, ms, guard_advice(recs))
        ms = drop_advice_from_measurements(ms, recs)
        recs = dedupe_advice(recs)
        model_name = model
    with tracing.span("validate") as sp:
        ms = merge_repeats(ms)
        suspicious = [{"page": r.page, "text": r.text} for p in doc.pages for r in p.rows if INSTRUCTION_RE.search(r.text)]
        for m in ms:
            if m.printed_text and INSTRUCTION_RE.search(m.printed_text):
                m.issues.append("row_reads_like_an_instruction")
                m.status = "needs_review"
        issues = Counter(i.split(":")[0] for m in ms for i in m.issues)
        tracing.set_attrs(sp, soilx__proposed=sum(m.status == "proposed" for m in ms),
                          soilx__needs_review=sum(m.status == "needs_review" for m in ms),
                          **{f"soilx__issue__{k}": v for k, v in issues.items()})
    report = ReportInfo(**{**report.model_dump(), "sampled_on": _iso(report.sampled_on), "reported_on": _iso(report.reported_on)})
    seconds = usage.seconds if usage.calls else time.time() - t0
    return Extraction(
        document=DocumentInfo(
            file=Path(path).name, sha256=doc.sha256, pages=len(doc.pages),
            page_sources=[p.source for p in doc.pages], decimal_separator=doc.decimal_separator,
            hidden_text=doc.hidden, instruction_like_rows=suspicious,
        ),
        report=report,
        measurements=ms,
        recommendations=recs,
        run=RunInfo(method=method, model=model_name, seconds=round(seconds, 1), llm_calls=usage.calls,
                    prompt_tokens=usage.prompt_tokens, output_tokens=usage.output_tokens),
    )
