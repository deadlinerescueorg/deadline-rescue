# Architecture overview

The architecture overview now lives in the root
[ARCHITECTURE.md](../ARCHITECTURE.md), which covers the components and request
flow, the planner, the agent loop, data and ownership boundaries, deployment
and CI.

For the full design, threat models and results, see [design.md](design.md).

## Server text in English and Spanish

The UI sends `X-Chat-Language` (`en`, `es`, or the browser's tag such as
`es-MX`) on every `/api` request. `scheduling/language.py` reads it, then
`Accept-Language`, and falls back to English; endpoints receive the result
through the `RequestLanguage` dependency (or `PlanningContext.lang`). Every
sentence the server writes for the student comes from a small catalog with an
English and a Spanish template per key (`scheduling/texts_explain.py`,
`texts_whatif.py`, `texts_recap.py`, `texts_pace.py`, `texts_errors.py`,
`intake/texts_errors.py`, `agent/texts_errors.py`, `agent/messages.py`); a
test checks that both languages have the same keys and placeholders. The
English templates are the original wording, so English output is unchanged.
Explanations are never stored: they are derived from the stored plan on each
read, so a saved plan reads in either language. Errors raised as
`LocalizedHTTPException` keep their English `detail` in code, and a handler
installed on each app answers in the request's language. The model's tools,
the evaluations and the calendar files stay in English.
