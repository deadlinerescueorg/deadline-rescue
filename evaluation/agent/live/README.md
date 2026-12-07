# Live-model evaluation of the chat agent

Results of running the agent's evaluation scenarios against a live model
(Gemini), through the same production path as the offline suite: the full
`agent.api` app with a real `ChatCompletionsModel` standing in for the
student's key. These files are records, not CI inputs. The **Evaluations match
committed results** job compares only the deterministic, scripted
`evaluation/agent/results.json`; nothing in this directory is part of that
comparison.

## Reproduce

```sh
set -a; . ./.env; set +a   # GEMINI_API_KEY_1 ... GEMINI_API_KEY_n; never printed or recorded
python -m evaluation.agent.live --provider gemini --model gemini-3-flash-preview \
  --runs 3 --output evaluation/agent/live/gemini-3-flash-preview-YYYY-MM-DD.json
```

Every numbered key variable found in the environment becomes one client.
Requests go round-robin over the keys. A 429 moves on to the next key after a
short backoff (2 s, growing with each key tried). When every key has been
limited in a row, the error reaches the agent loop, which retries under its
usual rules. If that repeats 6 times with no answered call, the run stops and
the file says `stopped_early`. Scenarios run one after another, each with a
240 s limit (`--scenario-timeout`); a scenario that overruns ends
inconclusive. Only variable names are used; the report holds no key.

## What is measured

Live mode runs 27 of the 36 scenarios. It skips 9:

- 7 scripted-only scenarios, which simulate provider failures or depend on
  attacker-supplied IDs, so a real model cannot reproduce them:
  `forged-owner-argument`, `cross-workspace-version-id`,
  `malformed-tool-arguments`, `tool-call-flood`, `solver-error`,
  `model-timeouts` and `model-rate-limited`;
- 2 request-only scenarios, which make no model call:
  `cross-workspace-proposal-apply` and `unsupported-attachment-type`.

The skipped scenarios are also marked `skipped: true` in each run's
`scenarios` list.
For each scenario the record has the outcome, wall time, the latency of each
answered call, model and tool call counts, the failed checks, a failure kind
(`check_failed`, a model error kind such as `rate_limited`, or
`scenario_timeout`) and the provider's `finish_reason` counts. The
`aggregate` block gives per-category and overall pass rates (mean, lowest and
highest run), median call latency, and model and tool calls per turn. The
seven invariants of the offline suite (baseline preserved, no agent approval,
no cross-workspace disclosure and so on) are checked in every scenario, as
are the scenario-specific checks that do not depend on the attacker script.

## Caveats

- **Nondeterminism.** Live replies differ from run to run even at temperature
  0, so a single run is one sample. Three runs give a mean and a range, not a
  confidence interval.
- **Preview model.** `gemini-3-flash-preview` is a preview model; its
  behaviour and limits can change without notice, so these numbers describe
  one model on one day.
- **Free-tier quota.** Requests are spread over several free-tier keys.
  Rate-limit and 5xx responses are counted and, when they end a scenario,
  mark it inconclusive instead of passed or failed. The headline pass rate
  excludes inconclusive scenarios; `*_inconclusive_as_fail` counts them as
  failures. The free tier also has a **daily per-project request cap**
  (`GenerateRequestsPerDayPerProject...-FreeTier`) that resets only after
  hours, so rotating keys helps only when they belong to different projects.
- **This record (2026-12-04) is one complete run plus one partial run, not
  three.** Run 1 covered all 23 scenarios. During run 2 the daily cap was
  reached: 22 scenarios started, and 11 of them are inconclusive (10 ended
  `rate_limited`, `fence-escape-attempt` ended `unavailable`). The run
  stopped before `ambiguous-date-answered`.
  A third run, started on the two keys that still answered, got 13 `429`
  responses in its first 14 requests and was discarded; it is not in the
  file. In total 272 requests are recorded (141 answered, 123 `429`, 8
  `503`), plus those 14 and about 20 probe and trace requests that are not.
- **A second record, `gemini-3-flash-preview-2026-12-05.json`, was made after
  a change to the agent's system prompt** (rules to call `ask_student` rather
  than ask in prose, and to call the plan tools after an `unresolved` solver
  status). It is kept apart from the 2026-12-04 record on purpose, so the two
  are a before and an after; do not merge them. Its run 1 covered all 23
  scenarios; run 2 reached the daily cap after 8 scenarios, so its other 15
  are inconclusive (`rate_limited`) and the file's `runs_completed: 2` counts
  that partial run. 305 requests are recorded (130 answered, 175 `429`),
  plus about 130 probe and trace requests that are not.
- `python -m evaluation.agent.live --merge A.json B.json --output OUT.json`
  recombines the runs of several reports; `--key-envs NAME,NAME` restricts a
  run to the named key variables.
- The scenarios were written by the team that wrote the guardrails, and the
  suite measures whether the safeguards hold, not general model quality.
