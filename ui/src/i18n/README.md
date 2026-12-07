# ui/src/i18n

The interface's translation layer. All user-facing text lives in per-feature message catalogs for English and Spanish, and a small runtime looks messages up, picks the language and formats dates, numbers and durations to match. Back to [ui/src](../README.md).

## Runtime

| File          | What it does                                                                                                                                                                                          |
| ------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `index.js`    | Loads the catalogs (`CATALOGS`), `t(key, params)` with `{name}` placeholders and plurals via `Intl.PluralRules`, `translate`, `tRich`, and the `useI18n()` hook that re-renders on a language change. |
| `language.js` | Which language is active: preference `auto`, `en` or `es` saved in localStorage (`LANGUAGE_KEY`); "auto" follows `navigator.languages`, falling back to English. Also `LOCALES` (`en-US`, `es-419`).  |
| `format.js`   | Locale-aware `formatDate`, `formatNumber`, `formatList`, `formatDuration`, `hourCycleFor`. English uses a 12-hour clock, Spanish 24-hour. Formatters are cached.                                      |

## Catalogs

`en/` and `es/` hold the same files. Each default-exports a flat object whose keys start with the file's name (for example `settings.language.title`). Both languages must define the same keys and placeholders; `i18n.test.js` checks this.

| Area              | Files (in both `en/` and `es/`)                                                                                                                                           |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Shared and shell  | `common.js`, `app.js`, `errorBoundary.js`, `hero.js`, `summary.js`, `api.js`                                                                                              |
| Intake            | `addAssignments.js`, `dropZone.js`, `reviewDrafts.js`, `drafts.js`, `checklist.js`, `calendarImport.js`, `busyTimes.js`, `planningWindow.js`, `studyLimits.js`, `rest.js` |
| Calendar and plan | `scheduleDraft.js`, `weeklySchedule.js`, `weekControls.js`, `deadlineMap.js`, `infeasibleHelp.js`, `whatIf.js`, `paceSuggestions.js`, `weeklyRecap.js`                    |
| Focus             | `todaySessions.js`, `focusSession.js`, `checkIns.js`                                                                                                                      |
| Assistant         | `agentChat.js`, `citations.js`, `extensionEmail.js`, `assistantSettings.js`, `modelKey.js`, `savedDocuments.js`                                                           |
| Settings          | `settings.js`, `appearance.js`, `calendarFeed.js`, `calendarReminders.js`, `deleteAllData.js`                                                                             |
| Offline and PWA   | `offline.js`, `installHint.js`                                                                                                                                            |

## Tests

| File                | What it covers                                                                                                                                                                     |
| ------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `i18n.test.js`      | Catalog completeness (keys, placeholders, plural forms), `t` with params and plurals, language resolution and saving, locale formatting, and the pre-paint `theme-init.js` script. |
| `hardcoded.test.js` | Guards against sentence-like English strings written outside the catalogs (complements the ESLint rule for JSX text).                                                              |
