# agent

The conversational planning agent. It runs one chat turn at a time on the student's own model key (bring-your-own-key), lets the model call a fixed set of tools, and ends each turn in a known state. The tools reuse the `intake/` handlers (documents, tasks, library, calendar import) and the `scheduling/` handlers (plans, replanning, validation, explanations) directly, so the agent goes through the same checks as the UI. Changes the agent suggests are stored as proposals and only applied when the student selects Apply. `agent.api:app` is the full application: the agent routes, with the scheduling app and, under it, intake and the built UI mounted at `/`.

| File | What it does |
| --- | --- |
| `__init__.py` | Package docstring only. |
| `api.py` | FastAPI app and router (prefix `/api/agent`, same-origin check on every route). Routes: `POST /chat`, `GET /history`, `DELETE /history`, `POST /key/test`, `POST /extension-draft`, `POST /proposals/{proposal_id}/apply`, `POST /proposals/{proposal_id}/dismiss`. Builds `Services`, `ChatInput`, and mounts `scheduling_app` at `/`. |
| `loop.py` | One agent turn (`run_turn`, `TurnResult`): retrieves memory, routes through tool calls, forces a search when needed, and always finishes with a reply. |
| `tools.py` | Agent-callable tools with pydantic argument models (`TOOLS`, `tool_schemas`, `run_tool`, `ToolContext`, `ToolOutcome`), such as `get_workspace`, `search_documents`, `generate_plan`, `replan`, `propose_task_update`, `propose_constraints`. |
| `llm.py` | Chat-completions client with tool calling (`ChatCompletionsModel`, `ChatModel`, `ModelReply`, `ModelError`, `model_from_env`), with a total request deadline, retries and key redaction. |
| `providers.py` | Fixed allowlist of model providers (`Provider`, `provider_named`, `selected_provider`, `api_key_for`); no URL comes from the environment. |
| `byok.py` | Reads the student's provider, model and key from request headers (`user_model_settings`, `UserModelSettings`) and tests a key (`check_key`, `KeyCheck`). |
| `memory.py` | Workspace-scoped SQLite store `AgentStore`: chat turns, action log, decisions, proposals, and rate limits (`ChatMessage`, `Decision`, `Proposal`). |
| `guardrails.py` | Treats document text as untrusted data: `fence`, `clip`, `injection_signals`. |
| `policy.py` | Detects course-policy questions (`is_policy_question`, `policy_topics`) and runs the server-side search (`search_for`). |
| `sources.py` | Passage search and verbatim quote checks for cited answers (`search_passages`, `validate_quote`, `Citation`, `Passage`). |
| `stated_time.py` | Reads clock times the student wrote in earlier chat (`stated_time`, `remembered_time`, `clock_values`). |
| `proposals.py` | Applies progress, task-update and constraint proposals after Apply (`apply_proposal`) through the intake and scheduling handlers. |
| `rest_changes.py` | Rest-rule and exam-kind proposals: payloads, `apply_rest`, `apply_kind`, and the card text (`rest_card`, `kind_card`). |
| `extension.py` | Builds the extension-request email from server-owned facts (`Facts`, `suggest_deadline`, `build_prompt`, `check_paragraph`), with a template fallback. |
| `extension_es.py` | Spanish date, weekday and duration patterns for the extension fact check. |
| `identity.py` | Maps an authenticated proxy identity to the workspace owner (`owner_for`, `resolve_owner`, `install`). |
| `messages.py` | Fixed English and Spanish server text and language choice (`text`, `choose_language`, `model_error`). |
| `texts_errors.py` | English and Spanish text for non-chat HTTP errors. |
| `texts_extension.py` | English and Spanish wording for the extension email. |
| `texts_rest.py` | English and Spanish text for rest-rule and exam proposal cards. |
| `explain.py` | Re-exports the explanations now in `scheduling.explain`. |
| `requirements.txt` | Agent dependency: `httpx2`. |
| `tests/`, `tests/fixtures/` | Pytest suites for the API and turn loop, tools, memory, guardrails, ablation and evaluation harness, policy and sources, BYOK, providers and the LLM client, extension email, Spanish text, rest rules, triage, identity, workspace deletion, and stated times. `fixtures/gemini_tool_calls.json` is a recorded Gemini tool-call response. |

## Where to start

Read `api.py` for the routes, then `loop.py` for the turn flow, then `tools.py` for what the model can do.
