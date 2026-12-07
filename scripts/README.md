# Scripts

Maintenance and demo tooling that sits beside the application packages. The Python scripts are run from the repository root as modules (`python -m scripts.<name>`). CI calls `compare_results` and `check_required_checks`; `aggregate_runs` and `record_transcript` work on the output of `evaluation/` and `agent`; `demo` starts the full `agent.api:app` for the class demo (see [`docs/demo.md`](../docs/demo.md)); the shell scripts wrap `gh` and `ffmpeg` for repository setup and README screenshots. Tests for the Python scripts are in `scripts/tests/` and run with the rest of the suite.

## Where to start

For a live demo, `docs/demo.md` and `scripts/demo.py`. For CI behaviour, `compare_results.py` and `check_required_checks.py`.

## Files

| File | What it does |
| --- | --- |
| `__init__.py` | Makes `scripts` importable so `python -m scripts.<name>` works. |
| `aggregate_runs.py` | Combines several real-model evaluation reports (JSON) into mean and range per model (`aggregate`, `Spread`, `markdown`). |
| `check_markdown_links.py` | Offline check that relative links, images and anchors in tracked `.md` files resolve (`check`, `links_in`, `anchors`). |
| `check_required_checks.py` | Verifies every required status check named in `.github/rulesets/` can still be reported by a workflow job, so renamed jobs do not block pull requests. |
| `compare_results.py` | Compares a fresh evaluation run with the committed results file, ignoring wall-clock fields (`compare`); used by CI. |
| `demo.py` | Prepares fresh databases and dated inputs, then serves (`--serve`), rehearses headlessly (`--rehearse`) or resets (`--reset`) the live demo. |
| `make-public.sh` | Makes the repository public and turns on the free protections (secret scanning, Dependabot, private reporting). Supports `--dry-run`. |
| `optimize-screenshots.sh` | Shrinks raw screenshot images from `ui/e2e/capture-screenshots.spec.js` into 128-colour files in `docs/screenshots/` using ffmpeg. |
| `record_transcript.py` | Records a Markdown transcript of the chat agent running a fixed scenario against the in-process app (`record`, `ScriptedModel`, `Recorder`); output goes under `evaluation/transcripts/`. |
| `tests/` | One `test_*.py` per Python script: `aggregate_runs`, `check_markdown_links`, `check_required_checks`, `compare_results`, `demo`, `record_transcript`. |

## Root files

| File | What it does |
| --- | --- |
| [`../pyproject.toml`](../pyproject.toml) | Configuration for ruff, mypy, pytest (test paths, import mode) and coverage; not a packaging manifest. |
| [`../conftest.py`](../conftest.py) | Shared pytest fixture that keeps every test offline (empty reasoning-model catalog). |
| [`../requirements-dev.txt`](../requirements-dev.txt) | Development and CI tools (pytest, coverage, mypy) plus the three package requirements. |
| [`../requirements.lock`](../requirements.lock) | Hash-pinned lock compiled from `requirements-dev.txt` with `uv pip compile`. |
| `requirements.txt` in `intake/`, `scheduling/` and `agent/` | Runtime dependencies for each package; they exist in each package folder. |
| [`../_typos.toml`](../_typos.toml) | Allowed words and patterns for the `typos` spell checker. |
| [`../SECURITY.md`](../SECURITY.md) | Security policy and how to report a vulnerability privately. |
| [`../.pre-commit-config.yaml`](../.pre-commit-config.yaml) | Pre-commit hooks (whitespace, file checks, key detection, gitleaks, typos). |
