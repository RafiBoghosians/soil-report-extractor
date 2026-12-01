# AI tools and workflow

The brief expects AI tools to be used. This is what I used and how, including where I
did not trust the tool.

## Tools

| Tool | Used for |
|---|---|
| **Claude Code** (Anthropic's coding agent, desktop app, Claude Opus model) | Pair-programming the whole repository: reading the task and the reports, research, design discussion, code, tests, evaluation runs, documentation |
| **Qwen2.5-VL 7B** in local **Ollama** | The model inside the feature (v1). Chosen because it is free, runs offline on a laptop CPU, reads several languages and also accepts images |
| Tesseract OCR | Scan and photo path |
| Docker | One-command, reproducible runs; no local Python needed |

## Workflow

1. **Understand the problem before code.** Claude Code read the task PDF and the two orchard reports page by page (as images and as text) and listed what makes them hard: decimal commas, ‰, Italian names, labels and values in separate text blocks, the same nutrient in kg/ha and mg/kg on different pages, censored values (`< 140`), indicative flags, advice tables next to results. Those notes became test cases and the gold-set rules.
2. **Product research.** I looked at AygiGen's public website and its public app to understand how lab reports are stored (originals kept as received; measurements and lab advice as separate record types; AI proposals accepted by people). The output schema follows those record shapes so the feature fits the backend. Only publicly served information was read.
3. **Design first.** Decisions taken in conversation, then written down: the model points at word ids instead of typing numbers; a deterministic validator; a catalog instead of prompt knowledge; a rules baseline; local model for cost and privacy.
4. **Gold data.** Values were transcribed from the page images with Claude Code, then I checked every value by hand against the PDF (recorded in each gold file's `labelled_by`). The labelling rules (repeated values, calculated values, optional values in prose) are written in each file's `notes`.
5. **Build in small verified steps.** Each module was run on the real reports before moving on: for example the layout output was printed and read line by line, which exposed the AGRI value boxes drifting off their labels and led to the alignment algorithm, and exposed subscript digits looking like values. Unit tests were added for each such case; one test caught a real bug (two numbers on one line merged into one column).
6. **Evaluate, read the failures, fix the cause.** Every run writes a per-value diff (`results/<method>/<report>.diff.csv`); fixes went into the catalog, layout or validator, not into report-specific hacks.
7. **Attack it, then measure the fix.** For security and privacy I had Claude Code build the attack first (a report with hidden and visible prompt injections; a leak check for personal data) and run it before any fix, so every claim has a before and after. The injection test found a real hole (hidden text proposed without review) that the design had missed.
8. **Fresh review at the end.** A separate pass read every file again as a reviewer. It found edge cases the test set could not show (a decimal range read as a phone number, the Italian "AI SENSI" read as an instruction, a typed value matched to the wrong copy of a number) and fixed them with tests. The metrics did not move, which is the point: these guard the held-out report.
9. **Test on labs it has never seen.** After the code was finished, three public example reports from other labs (Australia, Virginia, Oregon) were run once, untouched, and every proposed value was checked against the PDF. The honest result (safe values, but a much higher review load and errors in secondary fields) is reported before any fix; the general fixes that followed are listed separately, with before and after.

## Where I did not trust the AI

- **Gold values** are never taken from the extractor's own runs. They were read from the page images and every one was checked by a person against the PDF, because grading a model with model-made answers proves nothing.
- **Personal data.** The final review found that the coding agent had copied a lab employee's name and mobile number from a private report into a unit test while writing the phone-number rule. It was replaced with a made-up name, and scanning every file to be published for the private reports' names is now part of the release check.
- **Numbers and locations** in the product are never produced by the model; code reads them from the document.
- **Claims in the docs** (results, timings) come from files the evaluation wrote, not from memory.
- Suggestions that would have overfit the three reports (special cases per lab) were rejected in favour of general rules plus catalog entries.

## What I would add with more time

An LLM-as-judge is not needed for numeric fields (exact comparison is better), but it is
the right tool for the prose advice notes planned for v2: a judge prompt with a rubric
(is every advised action from the report present, nothing invented), itself checked
against expert labels before it is trusted.
