# Soil report extractor

Reads a soil laboratory report (PDF or photo, any lab, any language) and proposes each
measurement as a checked, structured value with the page, position and printed text it
came from. The lab's advice is kept in a separate list. Built as the AygiGen Applied AI
Engineer practical task.

- **[DESIGN.md](DESIGN.md)**: how I would build this from research to production, and why.
- **[RESULTS.md](RESULTS.md)**: what v1 scores on the three reports, and where it fails.
- **[AI_TOOLS.md](AI_TOOLS.md)**: the AI tools and workflow I used.

## How it works in one paragraph

The document is turned into words with bounding boxes (PDF text layer, or OCR for
scans and photos), and the words into rows and columns by geometry. A model reads that
layout with every number tagged by an id, and answers only *which id is the value of
which property, in which unit, and what is advice*. Code then reads the number, parses
it, normalises the unit, checks it against an analyte catalog (names in 8 languages,
plausible ranges), merges values repeated on several pages, and marks anything doubtful
for review. The model never types a number or a location, so it cannot invent one.

The default method (`hybrid`) runs a no-model rules reader next to the model: a value
both pick is proposed, a value only one picks goes to review. Advice and report details
come from the model, checked by code.

A report is treated as untrusted input: text a person cannot see on the page (white,
covered or tiny) is never read, and rows that address a machine are flagged; a test
report with six injection attacks gets none of its planted values through. Names,
addresses, phone and client numbers are masked before any model call, and a remote
model server refuses unmasked text. Every run is an OpenTelemetry trace with no report
text in it. Details in DESIGN.md sections 8 to 10.

## Run it

Needs Docker and an Ollama with a model (default `qwen2.5vl:7b`, about 6 GB). No local Python.

```bash
# 1. the model (skip if you already run Ollama on port 11434)
docker compose --profile ollama up -d ollama
docker compose exec ollama ollama pull qwen2.5vl:7b

# 2. extract one report (PDF, JPG or PNG)
docker compose run --rm soilx extract data/reports/penn_state_tree_fruit.pdf --out out.json

#    without a model: the rules baseline
docker compose run --rm soilx extract data/reports/penn_state_tree_fruit.pdf --method rules

#    see exactly what the model reads
docker compose run --rm soilx layout data/reports/penn_state_tree_fruit.pdf

# 3. evaluate against the gold set and write results/
docker compose run --rm soilx eval --methods rules,llm,hybrid

# 4. traces: every run is an OpenTelemetry trace (no report text in it)
docker compose run --rm soilx trace              # span tree of the last run
docker compose run --rm soilx trace --summary    # review rate, latency, tokens, cache hits over all runs
#    optional UI: docker compose --profile tracing up -d jaeger, then run with
#    -e OTEL_EXPORTER_OTLP_ENDPOINT=http://jaeger:4318 and open http://localhost:16686

# 5. unit tests
docker compose run --rm --entrypoint pytest soilx -q
```

Settings (environment or `.env`): `OLLAMA_URL` (default `http://host.docker.internal:11434`),
`SOILX_MODEL`, `SOILX_REDACT` (default `1`: personal data is masked before every model
call; a model server that is not on this machine refuses unmasked text). Model answers are cached in `.cache/llm/` by prompt hash, so repeated
evaluation runs are fast and reproducible. To use another provider, replace
`complete_json` in `src/soilx/llm.py`.

**Speed:** on a laptop CPU (no GPU) the 7B model needs 1 to 4 minutes per page. That is
a property of the free local setup, not of the design; a GPU or a hosted model brings
it to seconds. On hybrid CPUs set `SOILX_THREADS` below the core count (see `.env.example`):
using all 16 threads made generation 25x slower here.

## Repository

```
src/soilx/
  layout.py         PDF/photo -> words with boxes -> rows and columns (alignment, OCR)
  extract_llm.py    model reads the layout, returns word ids
  extract_rules.py  no-model baseline
  validate.py       parsing, units, catalog checks, repeats, review flags
  redact.py         masks names, addresses, phone and client numbers before any model call
  catalog.py        analyte codes, multilingual names, plausible ranges
  numbers.py        decimal conventions and unit conversion
  schema.py         output schema (follows AygiGen's DD-02 / DD-10 record shapes)
  llm.py            model client with on-disk cache; refuses unmasked text to a remote server
  tracing.py        OpenTelemetry spans per step, local JSONL or OTLP export, trace viewer
eval/
  gold/             hand-checked expected values for each report
  evaluate.py       metrics, per-value diffs, summary
  make_photos.py    photo-like copies for the OCR path
  make_attack.py    prompt-injection copy of the Penn State report (hidden and visible attacks)
results/            outputs and scores of every method (checked in)
  unseen/           three labs never seen in development: before/ and after/ the fixes (RESULTS.md)
data/reports/       reports used (see data/reports/README.md)
tests/              unit tests
out/                your own runs (not committed)
```

## Reports used

- Penn State AASL sample soil test report for tree fruits: [link](https://agsci.psu.edu/aasl/soil-testing/fertility/handbooks/tree-fruits/forms/sample-soil-test-report-for-tree-fruits)
- Unseen-lab test (public examples, run once untuned; see RESULTS.md): [Southern Cross University EAL, Australia](https://www.scu.edu.au/media/scu-dep/services/environmental-analysis-laboratory/documents/Example-EAL-Soil-RA-PACK-003-Report.pdf), [Virginia Tech, USA](https://www.soiltest.vt.edu/content/dam/soiltest_vt_edu/PDF/example-farm-report.pdf), [Oregon State Soil Health Lab, USA](https://cropandsoil.oregonstate.edu/sites/agscid7/files/crop-soil/soilhealthlab/shl-example-soil-report.pdf)
- AGRI 2000 Italia soil report (2022) and Eurofins Agro soil report (2024), attached to the task by AygiGen. Not published here because they contain personal data; see `data/reports/README.md`.
