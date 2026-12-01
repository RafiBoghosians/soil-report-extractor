"""Command line.

    python -m soilx extract REPORT.pdf [--method hybrid|rules|llm|hybrid-vision|llm-vision] [--out out.json]
    python -m soilx layout REPORT.pdf            # show what the model sees
    python -m soilx eval [--methods rules,llm]   # run the test set and write results/
    python -m soilx trace [TRACE_ID]             # span tree of the last (or a given) run
    python -m soilx trace --summary              # monitoring view over all stored runs
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .llm import DEFAULT_MODEL


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="soilx", description="Soil lab report to structured measurements")
    sub = ap.add_subparsers(dest="cmd", required=True)

    e = sub.add_parser("extract", help="extract one report (PDF or photo)")
    e.add_argument("file")
    e.add_argument("--method", default="hybrid", choices=["llm", "rules", "hybrid", "llm-vision", "hybrid-vision"])
    e.add_argument("--model", default=DEFAULT_MODEL)
    e.add_argument("--out")

    lay = sub.add_parser("layout", help="print the layout text the model sees")
    lay.add_argument("file")

    ev = sub.add_parser("eval", help="evaluate against the gold set")
    ev.add_argument("--methods", default="rules,llm,hybrid")
    ev.add_argument("--model", default=DEFAULT_MODEL)
    ev.add_argument("--reports", default="data/reports")
    ev.add_argument("--gold", default="eval/gold")
    ev.add_argument("--out", default="results")
    ev.add_argument("--only", help="comma-separated case names, e.g. penn_state_tree_fruit_photo")

    tr = sub.add_parser("trace", help="print the span tree of the last run, or of TRACE_ID")
    tr.add_argument("trace_id", nargs="?")
    tr.add_argument("--summary", action="store_true", help="monitoring view over all stored traces")

    a = ap.parse_args(argv)
    if a.cmd == "extract":
        from .pipeline import run
        res = run(a.file, method=a.method, model=a.model)
        text = res.model_dump_json(indent=2)
        if a.out:
            Path(a.out).parent.mkdir(parents=True, exist_ok=True)
            Path(a.out).write_text(text, encoding="utf-8")
            n = len(res.measurements)
            r = sum(1 for m in res.measurements if m.status == "needs_review")
            print(f"{res.document.file}: {n} measurements ({r} need review), "
                  f"{sum(len(x.amounts) for x in res.recommendations)} advised amounts -> {a.out}  (trace {res.run.trace_id})")
        else:
            sys.stdout.write(text + "\n")
    elif a.cmd == "layout":
        from .layout import layout_text, load
        doc = load(a.file)
        for p in doc.pages:
            print(f"===== page {p.number} ({p.source}, decimal '{doc.decimal_separator}')")
            print(layout_text(p))
    elif a.cmd == "trace":
        from .tracing import render, summary
        print(summary() if a.summary else render(a.trace_id))
    elif a.cmd == "eval":
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from eval.evaluate import run_eval
        run_eval(a.methods.split(","), a.model, a.reports, a.gold, a.out, a.only.split(",") if a.only else None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
