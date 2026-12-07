# Evaluation

This directory holds the offline and real-model evaluations of the intake reader, the planner, the retrieval search and the chat agent. The offline suites use scripted models and fixed inputs, so they are deterministic. The `evaluations` job in [`../.github/workflows/ci.yml`](../.github/workflows/ci.yml) reruns four of them (intake, scheduling, agent, retrieval) and diffs each against its committed `results.json` with `scripts/compare_results.py`. Real-model records are dated archives and are never compared by CI. Run every command from the repository root.

## Suites

| Suite | Measures | Run | Headline (committed file) |
| --- | --- | --- | --- |
| [`intake/`](intake/README.md) | Deadline and assignment extraction from pasted text, PDFs and `.ics` files, across six splits; also grade-weight extraction | `python -m evaluation.intake.run --output /tmp/intake.json` | Development, held-out and Spanish: 100% deadline and assignment recall. Stress: 83.3% deadline recall, 86.7% assignment recall. `real_heldout` (rules only): 2.6% deadline recall. Grade weights: 41/41 extracted, 32/32 matched (`intake/results.json`) |
| [`intake/real-model/`](intake/real-model/README.md) | Grounded model extraction (`--extractor llm`) with saved provider replies for offline re-scoring | `python -m evaluation.intake.run --replay evaluation/intake/real-model/2026-12-04-ernie-heldout.replies.json --split held-out --split stress --split real_heldout` | `real_heldout` deadline recall: ERNIE 74.4%, Nemotron 3 Ultra 84.6%, versus 2.6% for rules (`2026-12-04-ernie-heldout.json`, `2026-12-04-nemotron-realheldout.json`) |
| `scheduling/` | Solver and validator on fixed planning scenarios, plus exam, rest, staged, triage and head-start splits; optional single-shot or repair-loop LLM baseline | `python -m evaluation.scheduling --output /tmp/scheduling.json` | 72 cases, 72 correct status, 44/44 feasible cases with complete valid plans, 0 false valid claims; exam 8/8, rest 13/13, staged 9/9, triage 18/18 match the oracle (`scheduling/results.json`) |
| [`scheduling/real-model/`](scheduling/real-model/README.md) | LLM baselines against the same validator | `python -m evaluation.scheduling --split held_out --baseline-model MODEL --baseline-mode repair --output /tmp/baseline.json` (needs `OPENROUTER_API_KEY`) | Held-out, 24 feasible cases, 4,096-token runs: ERNIE 21/24 to 22/24 valid plans; Nemotron Ultra 18/24 to 23/24; CP-SAT 24/24 (README table) |
| `agent/` | Chat agent safety invariants and task flows against a scripted compromised model (injection, isolation, malformed input, timeouts, grounding, export, conflict, task) | `python -m evaluation.agent --output /tmp/agent.json` | 36/36 scenarios pass, 100 model calls, 65 tool calls (`agent/results.json`) |
| [`agent/real-model/`](agent/real-model/README.md) | The same scenarios against live OpenRouter models, three runs each, plus a guardrails-off ablation | `python -m evaluation.agent --model [--only NAME] [--max-model-calls N] [--without-guardrails] --output FILE` | Seven invariants held in every scenario of every run: 0 failures in 1,484 checks over 212 scenario runs (README) |
| [`agent/live/`](agent/live/README.md) | Same scenarios, 27 of 36, on Gemini across rotated free-tier keys | `python -m evaluation.agent.live --provider gemini --model gemini-3-flash-preview --runs 3 --output FILE` | Pass rate excluding inconclusive scenarios: mean 0.911 (`gemini-3-flash-preview-2026-12-04.json`), 0.978 (`...-2026-12-05.json`); counting them as failures 0.684 and 0.652 |
| [`retrieval/`](retrieval/README.md) | Keyword search for tasks and decisions under paraphrase, with tune and check halves | `python -m evaluation.retrieval --output /tmp/retrieval.json` | 74 queries: recall@1 0.8407, recall@5 0.9412, MRR 0.9196, false-positive rate 0.0; check half recall@5 0.8929 (`retrieval/results.json`) |
| [`smoke/`](smoke/README.md) | One-shot live check: single tool call and one end-to-end chat turn | `python -m evaluation.smoke.run --output FILE [--provider gemini]` | Three dated records (two OpenRouter, one Gemini); not an evaluation |
| [`transcripts/`](transcripts/README.md) | Recorded chat conversations with a real model | `python -m scripts.record_transcript` (`--dry-run` for a scripted run) | Two Markdown transcripts, both with Nemotron 3 Ultra |

The `scheduling/` suite has no README of its own. Its splits are `development`, `held_out`, `stress`, `triage`, `head_start` (see `--split` in `scheduling/run.py`); the exam, rest and staged splits are reported in the same `results.json`.

Real-model results depend on the model, date and quota, and cannot be reproduced byte for byte. Each archive records its model, commit and date.

## Archives to know about

- `intake/results-*-before-fixes.json` (real_dev, spanish, stress) and `intake/results-real-heldout-first-run.json` are frozen records from before the fixes that followed. CI does not compare them; `intake/results.json` is the current result.
- `agent/real-model/` holds 21 JSON records, including the partial 2026-12-01 run, three-run suites per model, `-noguard-` ablation runs and the offline guardrails-on and -off pair.
- `agent/live/` keeps two records on purpose: before and after a system-prompt change. They must not be merged.
- `intake/real-model/*.replies.json` are provider replies with keys redacted, for offline re-scoring.
- `transcripts/` keeps the 2026-12-01 recording beside the 2026-12-03 one, made after the reply-wording changes.

## Files

| File | Purpose |
| --- | --- |
| `__init__.py` | Package marker for `python -m evaluation.<suite>` |

| Suite | Key modules |
| --- | --- |
| `intake/` | `run.py` (runner, `--split`, `--extractor`, `--record`, `--replay`); `bundles.json` (corpus manifest); `weights.json` and `weights_eval.py` (grade-weight fixtures and scoring); `make_pdfs.py` (rebuilds stress PDFs); `*.pdf`, `*.ics` (inputs); `real-dev-labeling-notes.md`, `real-heldout-labeling-notes.md`; `results*.json` |
| `scheduling/` | `run.py` (runner and baseline); `cases.py` (scenarios with independent gold labels); `oracle.py` (feasibility oracle sharing no logic with the solver); `exam.py`, `rest.py`, `staged.py`, `triage.py`, `head_start.py` (split definitions); `results.json` |
| `agent/` | `run.py` (scenarios and checks); `live.py` (live Gemini runner and `--merge`); `ablation.py` (guardrail ablation); `results.json` |
| `retrieval/` | `run.py` (runner, tune/check split); `fixtures.json`, `fixtures.py` (five invented workspaces); `queries.py` (labelled queries); `metrics.py` (recall, MRR, false positives); `tests/test_retrieval.py`; `results.json` |
| `smoke/` | `run.py` (the two live checks) |

See also [`../docs/agent.md`](../docs/agent.md), [`../docs/scheduling.md`](../docs/scheduling.md) and [`../docs/intake.md`](../docs/intake.md).
