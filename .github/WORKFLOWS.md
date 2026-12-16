# .github

GitHub configuration: CI workflows, dependency updates and repository rulesets. There are no issue or pull request templates and no CODEOWNERS file.

## Workflows (`workflows/`)

| File | Triggers | Jobs |
| --- | --- | --- |
| `ci.yml` (CI) | push to `main`, pull requests, manual | **Lint & type-check (Python)**: pre-commit (ruff, formatting, file hygiene, actionlint), gitleaks over full history, `mypy --strict`, and a check that `requirements.lock` is not stale. **Tests (Python 3.11 / 3.12 / 3.13 / 3.14)**: `pytest` with coverage, one job per version. **Evaluations match committed results**: reruns the intake, scheduling, agent adversarial and retrieval evaluations offline and diffs them against the committed JSON. **UI (lint, test, build)**: `npm ci`, lint, Prettier check, Vitest, production build. **E2E (demo scenarios)**: installs Chromium and runs `npm run test:e2e`. |
| `codeql.yml` (CodeQL) | push to `main`, pull requests, weekly Monday, manual | **Analyze** matrix over `python`, `javascript-typescript` and `actions`. |
| `dependency-review.yml` | pull requests | **Dependency review**: fails on newly introduced dependencies with high severity or worse. |
| `audit.yml` (Dependency audit) | pushes and pull requests touching requirement or npm lock files, weekly Monday, manual | **pip-audit**: audits `requirements.lock` (Python 3.12 and 3.11 pins) and the runtime requirements. **npm audit**: `npm audit --audit-level=high` in `ui/`. |
| `scorecard.yml` (Scorecard) | push to `main`, branch protection changes, weekly Monday, manual | **Scorecard analysis**: OpenSSF Scorecard, results uploaded as SARIF. |

All actions are pinned to commit SHAs.

## Dependabot (`dependabot.yml`)

Weekly on Mondays with a 7-day cooldown for pip (one grouped PR, only when a release leaves a requirement's range), npm in `ui/` (React packages grouped; minor and patch bumps grouped; majors separate) and GitHub Actions (all grouped). Commits use `chore(deps)` or `ci(deps)` prefixes.

## Rulesets (`rulesets/`)

Stored as JSON for reference; `scripts/check_required_checks.py` checks them against the workflows.

- `main.json` (active, applies to the default branch): blocks deletion and non-fast-forward pushes, requires pull requests, and requires these status checks:
  - Lint & type-check (Python)
  - Tests (Python 3.11), Tests (Python 3.12), Tests (Python 3.13), Tests (Python 3.14)
  - Evaluations match committed results
  - UI (lint, test, build)
  - E2E (demo scenarios)
  - Analyze (python), Analyze (javascript-typescript), Analyze (actions)
  - Dependency review
- `code-scanning.json` (active): requires CodeQL results, failing on high-or-higher security alerts and error-level alerts.

Dependency audit and Scorecard are not required checks. When a job is renamed, update `main.json` to match.
