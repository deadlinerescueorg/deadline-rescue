# Deadline Rescue · Web interface

React 19 + Vite front end for the whole app (assignment intake, review, weekly plan and the planning assistant). The built output, `ui/dist`, is served at `/` by `intake.api:app` (and therefore by the scheduling and agent apps that mount it).

## Development

Install once with `npm ci` in this directory (Node 24, pinned in `.nvmrc`). For hot reload while editing the React code, keep the API running on port 8000 (as above, or `python -m uvicorn agent.api:app --reload` for the full app with scheduling and the assistant) and start Vite in a second terminal:

```sh
npm run dev --prefix ui   # from the repository root, or `npm run dev` here
```

Open the URL Vite prints (usually <http://localhost:5173>). `ui/vite.config.js` proxies `/api` to <http://127.0.0.1:8000>, so cookies and the `X-Requested-With` header that every write carries work without CORS settings.

## Interface

The page leads with a one-sentence summary of where the student stands (`src/summary.js`) and the single next step, then three steps: **Add work** (paste text or drop a PDF, optionally an `.ics` calendar), **Check details** (only unclear deadlines and missing estimates are highlighted) and **Your plan** (approve and download; the week is a time grid with merged blocks, busy times and deadlines, or a one-day agenda below 700px). Finished steps fold to one line. The planning assistant sits beside the flow at 1100px and wider and behind a tab on phones. Time zone, first day, study limits, imported calendars, plan history and deleting all data live in the **Settings** drawer. Found assignments that are not saved yet survive a reload (`localStorage`, `src/persist.js`), and so does the latest unapproved draft (restored from plan history when its sessions have not started). Assistant replies render as Markdown without raw HTML, images or non-web links (`src/MessageBody.jsx`). When a plan cannot fit, the panel offers one-click changes (a higher daily limit, wider study hours) or a prefilled question for the assistant. **Settings → Assistant** (`src/AssistantSettings.jsx`) holds the student's own model key: a provider select (Gemini or OpenRouter), a key field with Show/Hide, a model field with suggestions, "Remember on this device", Save, "Test key" and "Forget key", a note that Google's unpaid tier may use prompts, and a link to get a key. `src/modelKey.js` keeps one `{provider, model, key}` entry under `deadline-rescue:model-key`, in `sessionStorage` by default and in `localStorage` when remembered (never both; Forget clears both). `src/api.js` adds `X-Model-Provider`, `X-Model-Name` and `X-Model-Key` to chat requests (`modelHeaders`) and to `POST /api/agent/key/test` (`testModelKey`), never to a URL or body. With no key, the chat panel says "Add your own Gemini or OpenRouter key to use the assistant", offers an "Add a key" button that opens the Assistant settings, and sends nothing; a `model:key_rejected` blocker shows an "Open Settings" button. Controls for optional routes (study limits, removing assignments or calendars, deleting all data) hide themselves when the server answers 404/405, so the standalone intake server still works.

Use **Try a change** in the plan panel to preview a new daily limit or an evening off. The calendar and deadline summary update after each edit. **Apply changes** saves the limits and generates a draft for review.

After a replan moves sessions, select **Replay moves** from the weekly schedule or select a moved block. Step through the old and new times and read each move's scheduling explanation. Reduced motion keeps the comparison still.

### Session check-ins

`src/CheckIns.jsx` renders **How did it go?** in the plan panel for sessions of the approved plan whose end time has passed and that have no check-in (`awaitingCheckIn` in `src/plan.js`; `src/useNow.js` re-reads the clock each minute). Each row has **Done**, **Partly** (15, 30 or 45 minute buttons that fit the session, and an **Other minutes** field up to its length) and **Missed**, each a plain button reachable by keyboard. The answer goes to `POST /api/scheduling/versions/{id}/checkins`; the result ("Nice. 1 hour logged.") is announced in a polite live region that takes focus, because the pressed row disappears. **Missed**, **Partly** and a **Done** that ends the plan then show **Replan the rest of my week**, which runs the same replan as **Replan, keeping what I can**. `App.jsx` keeps recorded check-ins per version (seeded from `latest-approved`) and reloads saved work without the full refresh, so doing the plan does not set the approval aside. `WeeklySchedule` marks each waiting session with a "How did it go?" link to the list. Tests: `CheckIns.test.jsx`, the check-in cases in `App.flows.test.jsx` and `plan.test.js`, and `e2e/scenario-2-missed.spec.js`.

## Fonts and themes

Fonts are self-hosted from npm (OFL): Newsreader for headings and Lexend for everything else. The banner's canvas shows seven days of scheduled study time starting today in the planning time zone. Its columns grow into place when the plan changes, and the grid responds to pointer movement. Select any day to see its sessions and times. Reduced motion keeps the finished chart still and skips the summary and drawer animations.

Every colour token in `src/style.css` is `light-dark(light, dark)`. **Settings → Appearance** (`src/AppearanceSettings.jsx`) offers a mode (**Match system**, the default, **Light** or **Dark**) and a palette (**Green**, the default, **Blue**, **Purple** or **Pink**), saved in localStorage by `src/theme.js` and applied as `data-theme` and `data-palette` on `<html>`. A palette swaps only the accent and surface tokens; the alert, daybreak and assignment colours stay the same. `public/theme-init.js` is a small same-origin script in `<head>` that applies the saved choice before first paint (no inline script, so a `script-src 'self'` policy allows it). `src/themeContrast.test.js` reads the tokens from the stylesheet and checks WCAG AA contrast for every palette in both modes.

## Checks

```sh
npm run lint && npm run format:check   # ESLint (incl. JSX accessibility) and Prettier
npm test                               # API client, helpers and React components (Vitest + Testing Library)
npm run build                          # production build into dist/
npm run test:e2e                       # the three demo scenarios in Chromium (Playwright)
```

### End-to-end tests

`e2e/` holds one Playwright spec per scenario in [`../docs/demo.md`](../docs/demo.md): a successful plan, recovery after a missed session, and clarify or cannot fit. They click through the real UI against the real API, upload the seeded PDF and `.ics` files through the file inputs and make no chat or model calls, so no key is needed. `playwright.config.js` starts the demo server itself (`vite build`, then `python -m scripts.demo --serve` on temporary databases), so no server needs to be running. The run is deterministic: the demo starts with `--now 2026-12-07T10:00:00-05:00` (a test-only flag of `scripts.demo`, see `e2e/clock.js`), each spec freezes the browser clock to the same instant, and the zone is America/New_York, so the time of day and weekday of the real run do not matter. The port (default 8000) must be free, or set `E2E_PORT`.

Setup: install the browser once with `npx playwright install chromium` (CI adds `--with-deps`), and activate the repository's Python virtual environment so `python` can import the app (or point `E2E_PYTHON` at its interpreter). Environment variables:

- `PLAYWRIGHT_CHROMIUM_EXECUTABLE`: path to a Chromium binary, for machines where Playwright's bundled headless shell cannot run. Leave it unset otherwise.
- `E2E_PYTHON`: Python used to start the demo (default `python`).
- `E2E_PORT`: port of the demo server (default 8000).
- `E2E_DIR`: scratch folder for the seed's databases and input files (default: a new temp folder).

On a failure CI uploads the `playwright-report` artifact (HTML report and traces). Locally only the list reporter runs; use `npm run test:e2e -- --reporter=html` and then `npx playwright show-report` to open a report.

Sample files for trying the upload flow are in [`../examples/`](../examples/); the walkthrough is in the [intake README](../intake/README.md#try-the-development-example).

## Map of ui/

| Path                   | Purpose                                                                                                                                      |
| ---------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| `package.json`         | Dependencies and scripts: `dev`, `build`, `lint`, `format`, `format:check`, `test` (Vitest), `test:watch`, `test:e2e` (Playwright), `icons`. |
| `package-lock.json`    | Locked npm dependency tree (CI installs with `npm ci`).                                                                                      |
| `vite.config.js`       | Vite and Vitest setup: React JSX, `/api` proxy to port 8000 in dev, service worker build manifest.                                           |
| `eslint.config.js`     | ESLint flat config: recommended, React Hooks, React Refresh, JSX accessibility, Prettier compatibility.                                      |
| `playwright.config.js` | Playwright config: builds the UI and starts the demo server for the end-to-end specs.                                                        |
| `index.html`           | Page shell: manifest and icon links, `theme-init.js`, and the `src/main.jsx` entry.                                                          |
| `scripts/`             | `generate-icons.mjs`, which renders `public/icons/` (run with `npm run icons`).                                                              |
| `public/`              | Static files copied to the build: manifests, service worker, theme script, icons. See [public/README.md](public/README.md).                  |
| `src/`                 | Application source and unit tests. See [src/README.md](src/README.md); translations are in [src/i18n/README.md](src/i18n/README.md).         |
| `e2e/`                 | Playwright specs and helpers. See [e2e/README.md](e2e/README.md).                                                                            |
