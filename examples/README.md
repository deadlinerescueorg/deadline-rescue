# Examples

Small sample inputs for trying the upload flow by hand and for tests. They are the same dates the walkthrough in the [intake README](../intake/README.md#try-the-development-example) and [`docs/intake.md`](../docs/intake.md) describe, so the expected results there match these files. Pre-commit hooks skip this folder (`.pre-commit-config.yaml`), and the review bot ignores the PDF.

## Files

| File | What it is and how it is used |
| --- | --- |
| `assignments.txt` | Plain text with two drafts: Problem Set 3 (due Nov 29, 2026, 5:00 PM) and a project checkpoint due "next Friday" (no usable date). Pasted into the UI by hand, and sent to `POST /api/intake/parse/text` in `intake/tests/test_intake.py`. |
| `assignments.pdf` | The same content as a selectable-text PDF, for the PDF upload route. Used by hand and in `agent/tests/test_agent_api.py` as a chat attachment. |
| `classes.ics` | A calendar with one weekly Monday and Wednesday 10:00-11:15 class (America/New_York, 4 occurrences, Nov 25 excluded). Imported with Nov 22, 2026 as the first day it gives three busy intervals. Used in `agent/tests/test_agent_api.py`, `test_agent_evaluation.py` and `test_agent_delete.py`. |

## Where to start

Follow the "Try the development example" steps in the intake README. The live demo does not use these files: `scripts/demo.py` writes its own dated inputs.
