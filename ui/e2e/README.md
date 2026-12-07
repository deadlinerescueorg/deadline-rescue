# ui/e2e

Playwright end-to-end specs. They drive the real UI in Chromium against the real API served by `python -m scripts.demo --serve` on throwaway databases, with no chat or model calls. `playwright.config.js` builds the UI and starts that server itself, runs one worker at a time, fixes the time zone to America/New_York, and every spec freezes the browser clock to the same instant (`clock.js`). Demo workspaces are chosen with `/?demo=fresh`, `/?demo=loaded` or `/?demo=missed`. The scenarios themselves are described in [`../../docs/demo.md`](../../docs/demo.md).

| File                                   | What it covers                                                                                                                                                       |
| -------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `scenario-1-plan.spec.js`              | Scenario 1: fresh workspace, add the busy calendar, extract the syllabus PDF, save assignments, make, approve and download the plan.                                 |
| `scenario-2-missed.spec.js`            | Scenario 2: report a missed session, replan from the offer, read why sessions moved, approve the new draft.                                                          |
| `scenario-3-clarify-or-no-fit.spec.js` | Scenario 3: an unclear deadline is flagged; an overloaded plan offers a one-click fix or "Make the best plan anyway"; drafting an extension email (nothing is sent). |
| `scenario-4-rest.spec.js`              | Scenario 4: rest rules in Settings shape the plan, and a plan that no longer fits says rest is the reason.                                                           |
| `scenario-switch.spec.js`              | Switching between the demo scenario URLs lands in the right workspace every time (no-store pages, cookie follows the URL).                                           |
| `accessibility.spec.js`                | axe-core check of the plan view and Settings in light and dark mode; serious and critical findings fail.                                                             |
| `appearance.spec.js`                   | Settings, Appearance: mode and palette apply at once, survive a reload and override the system scheme.                                                               |
| `spanish.spec.js`                      | Spanish interface: Settings and plan view translate, API requests ask for Spanish, the choice persists.                                                              |
| `assistant-key.spec.js`                | Without a model key the assistant asks for one and opens Settings, Assistant.                                                                                        |
| `calendar-feed.spec.js`                | Settings, Calendar: subscribe, fetch the public feed without a cookie, turn it off.                                                                                  |
| `calendar-week-controls.spec.js`       | Scrub the weekly calendar playhead, keep a pinned block, preview a dragged step link.                                                                                |
| `deadline-map.spec.js`                 | Deadlines highlight calendar blocks and open a validated slot picker.                                                                                                |
| `move-session.spec.js`                 | Moving a session by desktop drag or the keyboard agenda button; drops are checked for conflicts and saved as a draft.                                                |
| `plan-comparison.spec.js`              | Compare a draft with the current plan, switch mobile views, keep the exact preview.                                                                                  |
| `exam-prep.spec.js`                    | Mark an assignment as an exam; the plan spreads review over several days.                                                                                            |
| `focus-timer.spec.js`                  | Focus timer: pause, reload (state kept in localStorage), run over, check in with real minutes.                                                                       |
| `weekly-recap.spec.js`                 | Gentle weekly recap card: calm wording, dismiss and reopen.                                                                                                          |
| `what-if.spec.js`                      | "What if" preview shows a change without saving it; confirming saves and replans.                                                                                    |
| `offline.spec.js`                      | After one visit the service worker serves the cached plan offline, with writes disabled.                                                                             |
| `capture-screenshots.spec.js`          | Not a test of behaviour. Regenerates the README screenshots in `docs/screenshots/`; skipped unless `CAPTURE_SCREENSHOTS=1`.                                          |
| `record-demo.spec.js`                  | Not a test of behaviour. Records the silent demo video of the core path; skipped unless `RECORD_DEMO=1`.                                                             |
| `clock.js`                             | Helper: `E2E_NOW` (2026-12-07T10:00:00-05:00, also passed to the server as `--now`) and `freezeBrowserClock(page)`.                                                  |
| `inputs.js`                            | Helper: `seedFile(name)` returns the path of a file written by the demo seed (PDF, `.ics`, text) for file inputs.                                                    |

## Running

From `ui/`, with the repository's Python virtual environment active (so `python` can import the app) and the browser installed once with `npx playwright install chromium`:

```sh
npm run test:e2e                          # all specs
npx playwright test e2e/what-if.spec.js   # one spec
CAPTURE_SCREENSHOTS=1 npx playwright test e2e/capture-screenshots.spec.js
RECORD_DEMO=1 npx playwright test e2e/record-demo.spec.js
```

Optional environment variables, read by `playwright.config.js`: `E2E_PORT` (default 8000, must be free), `E2E_PYTHON` (default `python`), `E2E_DIR` (scratch folder, default a new temp folder), `PLAYWRIGHT_CHROMIUM_EXECUTABLE` (use another Chromium binary). Output goes to `ui/test-results/`; in CI an HTML report is also written.
