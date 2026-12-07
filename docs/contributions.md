# Contributions

Who built what, from git history and the handoff docs
([intake](intake.md), [scheduling](scheduling.md), [agent](agent.md)).
Kaitlyn Bassford built most of the project, including the agent, the whole
React UI, the integration of the three parts, and most of the later features,
evaluations, tooling and CI. Trisha Raji Srikanth built the first intake
foundation and Yicheng Liu built the scheduling core, and both are the base
the rest was built on.

| | Kaitlyn Bassford | Yicheng Liu | Trisha Raji Srikanth |
| --- | --- | --- | --- |
| GitHub | @dpologdvinity | @TIMETSS | @TrishaSrikanth-459 |
| Area | Person 3: agent, UI, integration, and later features across all areas | Person 2: scheduling | Person 1: intake and memory |
| Commits (non-merge) | 607 (95.4%) | 25 (3.9%) | 4 (0.6%) |
| Merged pull requests authored | 132 | 1 (#18) | 1 (#108) |
| Active dates | 2026-11-23 to 2026-12-07 | 2026-11-25 to 2026-11-26 | 2026-11-22 to 2026-12-04 |

## What each person built

**Kaitlyn Bassford.**

- **Agent** (`agent/`): the bounded decision loop, read-only tools, guardrails
  (untrusted-text fencing, injection flags, validated schemas), proposals with
  revision checks, workspace identity (cookie or authenticated proxy), memory,
  syllabus question answering with verified quotes, extension-email drafting,
  rest-rule and exam proposals in chat, and Spanish chat.
- **Bring-your-own-key chat:** the Gemini and OpenRouter providers, per-request
  key headers, the provider allowlist, key testing, and removing the server-side
  chat key so no server key is ever used for chat.
- **The React UI** (`ui/`, which grew out of `intake/ui`): the guided
  redesign, weekly time grid, settings drawer, chat panel, check-ins, focus
  timer, weekly recap, what-if preview, replay and drag-to-reschedule,
  four palettes with light and dark modes, the installable offline app,
  accessibility gates, and the Spanish interface.
- **Integration:** wiring intake, scheduling and the agent into one app with
  one workspace owner, and landing the other two parts on `main`.
- **Features across intake and scheduling** built on top of the other two
  areas: grounded model-assisted extraction, Spanish syllabi, grade-weight
  priority suggestions, staged subtasks, triage for overloaded plans, head
  starts, rest protection, exam spaced review, pace learning, the live calendar
  feed, reminders, the extension-email picker, and many parser, solver and
  storage fixes from review.
- **Evaluations:** the adversarial agent evaluation (22 scenarios at first,
  now 36), the guardrail ablation, the real-model and live Gemini runs, the
  LLM scheduling baselines, the retrieval evaluation, and the real-syllabus
  and Spanish splits of the intake evaluation.
- **Demo tooling:** `scripts/demo.py`, the runbook, the Playwright
  end-to-end specs and recording, screenshots and slides.
- **CI/CD and repository:** the GitHub Actions workflows, pre-commit hooks,
  gitleaks, CodeQL, dependency review, rulesets, the dependency lock, the
  conventional repository layout, and the design document and README.

**Yicheng Liu.** `scheduling/`: CP-SAT feasibility solver, independent
schedule validator, study windows, daily limits and prerequisites, replanning
that preserves completed and existing work, versioned drafts and approval,
`.ics` export, the confirmed-intake adapter, and the 60-scenario two-turn
planning evaluation. Matching UI pieces under `intake/ui` (weekly schedule,
moved-block highlighting, draft and approval views). Delivered as pull
request #18.

**Trisha Raji Srikanth.** `intake/`: assignment and document parsing
(`documents.py`, `calendars.py`), the intake API (`api.py`), SQLite
persistence and its tests, assignment progress and plan history, and the
24-bundle intake evaluation in `evaluation/intake/`. The initial repository
commit, and pull request #108 (partial-plan history and isolated uploads).
Pull requests #1 to #26 were opened from branches in her repository and
merged by Kaitlyn.

## How the numbers were counted

- `git log --no-merges --author=<name> origin/main` on 2026-12-07. Dependabot
  (7 commits) is excluded from the percentages, which are shares of the 636
  commits by the three team members.
- Kaitlyn's commits appear under two author names, "Kaitlyn" (337) and
  "Kaitlyn Bassford" (270), with one email address. `.mailmap` maps them to
  one identity. Yicheng's commits are authored as "TIME__" (GitHub account
  @TIMETSS).
- Merge commits are not counted above. Kaitlyn authored 240 of them (most by
  GitHub's merge button), Trisha 3 and Yicheng 0.
- Pull requests are merged pull requests by author from
  `gh pr list --state merged`: 132 by @dpologdvinity, 1 by @TIMETSS, 1 by
  @TrishaSrikanth-459 and 7 by Dependabot.
- Commit counts reflect git authorship only. They do not capture review,
  design discussion, or the size of each commit, and a few large commits
  (for example the scheduling pull request) bundle many days of work. Line
  counts are omitted.

## Process

Changes land on `main` through pull requests. Required CI checks must pass
and CodeRabbit reviews each pull request.
