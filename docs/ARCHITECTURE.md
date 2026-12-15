# LoopPilot Architecture

## High-level flow

```
User / Dashboard / API
        │
        ▼
   TaskManager ──► SQLite / PostgreSQL (tasks, events, approvals, llm_calls, benchmarks)
        │ enqueue
        ▼
   TaskWorker (asyncio queue, single sequential worker)
        │
        ▼
   Orchestrator  ──► Planner (LLM) ──► plan + success criteria
        │              DecisionMaker (LLM) ──► next action + expected outcome
        │
        ├── PolicyEngine (domain allowlist, sensitive actions → approval)
        ├── BrowserManager / Controller (Playwright Chromium)
        │       └── Observer (ARIA-ish element refs, text, screenshot artifacts)
        ├── VerificationEngine (action checks + task criteria)
        ├── RecoveryEngine (bounded retry / reinspect / replan / safe reset / human / stop)
        ├── Budget enforcement
        └── EventBus + persisted TaskEvent trace ──► SSE / dashboard
```

The orchestrator is deterministic. The LLM never executes tools directly: it proposes a JSON decision, and the engine validates it (schema + policy + budget), executes it, observes the result, verifies it, updates structured memory, and applies a bounded recovery strategy on failure.

## Execution loop

Each iteration:

1. Refresh task from DB and check cancellation.
2. Check execution budgets (iterations, duration, tokens, cost, consecutive failures). If exceeded → `BUDGET_EXCEEDED` failure and stop.
3. Observe the browser (DOM snapshot, interactive refs, page text, screenshot).
4. Create or revise the plan if needed (LLM planner; success criteria are fixed once created/provided).
5. Obtain the next action:
   - normal: LLM `DecisionMaker` returns validated action + optional expected-outcome assertions;
   - after a human approval: the previously approved action payload is executed directly.
6. Validate safety policy (allowlist, approval-required actions, sensitive fields).
7. Execute via Playwright controller (`navigate`, `click`, `fill`, `select`, `press`, `scroll`, `wait`, `back`, `save_results`) or handle `finish` / `request_human`.
8. Observe resulting state and run verification:
   - action-specific checks (e.g. HTTP status for navigation, input read-back for fills, selected option read-back for selects, state transition/assertions for clicks, persisted count for `save_results`);
   - LLM-supplied expected-outcome assertions;
   - for `finish`: task-level success criteria against page, extracted data, saved results and final result.
9. Update memory (completed steps, retries, failures, recent actions, verifications) and emit events.
10. On failure: classify failure category, consult recovery engine, apply bounded strategy, continue or terminate safely.

## Structured execution state

`task.state` (JSON/JSONB) holds the agent's memory:

- plan (`steps`, `revision`), `completed_steps`, `current_step`
- browser URL/title, `browser_initialized`, `last_known_good_url`
- `recent_actions`, `verifications`, `failures` (bounded lists)
- `retry_counts` per action fingerprint (SHA-256 hash; raw sensitive values are not stored in keys)
- `consecutive_failures`, `plan_revisions`, `safe_resets`
- counters: `iterations`, `browser_actions`, `successful_actions`, `failed_actions`, `recovery_attempts`, `verification_checks`, `verification_passed`
- `saved_results`, `extracted`
- `usage`: prompt/completion/total tokens, cost, LLM calls
- approval state: `pending_approval`, `approved_action`, `approval_history`, `rejection_context`, `paused_at`
- `final_result`

## LLM provider abstraction

`app/models/provider.py` defines `LLMProvider.complete()` returning `LLMResponse` with parsed structured output, tool calls, token usage, cost, model and latency.

`OpenAICompatibleProvider` (`app/models/openai_compatible.py`):

- works with any `/chat/completions` endpoint (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`);
- structured output modes:
  - `json` (default): `response_format={"type":"json_object"}` + JSON Schema instruction in the system prompt; robust JSON extraction from code fences/prose;
  - `tool`: forced function/tool call with the schema as function parameters;
- generic `tools` / `tool_choice` passthrough for tool-calling APIs;
- retries with exponential backoff on timeouts, transport errors, HTTP 429/5xx;
- error classification: `TIMEOUT`, `NETWORK_ERROR`, `CONTEXT_LIMIT`, `MODEL_ERROR`;
- token usage (prompt/completion/total) is read from the provider response and cost is computed from configured per-million-token rates (`Pricing`).

Every successful call is persisted in `llm_calls` and accumulated in task state; failed calls are recorded with status `error`.

## Browser layer

- `BrowserManager` owns the Playwright Chromium browser and one context/page per task (isolated storage). Contexts are kept alive while a task awaits human approval and closed on terminal/cancel states.
- `BrowserController` provides explicit-timeout operations: `goto`, `click`, `fill`, `select`, `press`, `scroll`, `wait`, `back`, screenshot and read-back helpers.
- `Observer` injects deterministic `data-lp-ref="eN"` refs onto visible interactive elements and captures: URL, title, headings, visible page text (truncated to `MAX_OBSERVATION_CHARS`), interactive elements (ref, role, name, value, type, href, checked), and a viewport screenshot stored under `ARTIFACTS_DIR/<task_id>/`.
- Actions reference elements by observation ref, not raw selectors. Click/press/fill/select read back results for verification.
- Playwright exceptions are mapped to `TIMEOUT` / `NETWORK_ERROR` / `BROWSER_ERROR`; stale/missing refs map to `INVALID_ACTION`.

## Verification

`app/verification/criteria.py` validates assertion objects against a strict schema (unknown types/fields are rejected). Supported assertions:

- Page: `url_contains`, `url_matches`, `title_contains`, `text_present`, `text_absent`, `element_exists`, `element_count_at_least` (CSS selector or role/name).
- Extracted data (`finish.extracted`): `field_present`, `field_equals`, `field_contains` with dot paths.
- Saved records (`save_results`): `saved_count_at_least`, `saved_field_value_count_at_least`, `saved_field_contains_count_at_least`, `saved_field_present_all`.
- Result: `result_contains`.

`VerificationEngine` returns `SUCCESS`, `RETRYABLE_FAILURE`, `PERMANENT_FAILURE`, `UNEXPECTED_STATE` or `NEEDS_HUMAN` with per-check details persisted as events and counted in verification metrics.

Hybrid criteria strategy:

- benchmark/API-provided criteria templates are used verbatim;
- otherwise the planner generates structured criteria which are schema-validated; criteria stay fixed on replans.

## Recovery

`RecoveryEngine` is deterministic and bounded by task budget:

- retry transient/verification failures with exponential delay (`max_retries_per_action`);
- re-inspect for invalid/stale element references and browser errors;
- revise the plan after retries fail (`max_plan_revisions`);
- return to the last known safe URL once if replans/retries are exhausted;
- request human intervention for explicit `request_human`/`NEEDS_HUMAN`;
- stop immediately for `BUDGET_EXCEEDED`, `SAFETY_VIOLATION`, `CONTEXT_LIMIT`, or unrecoverable failures.

## Safety controls

- **Domain allowlist** — navigation and link clicks to hosts outside `ALLOWED_DOMAINS` are blocked (`SAFETY_VIOLATION`). Navigation requests are also guarded at the browser-context level, and every landing page is validated after navigation/redirects; if a redirect escapes the allowlist the page is cleared and `SAFETY_VIOLATION` stops the task before any observation/action.
- **Approval checkpoints** — clicks/presses whose accessible element name matches `SENSITIVE_ACTION_PATTERNS` (purchase, checkout, delete, send, publish, transfer, password/security changes) create a persisted `ApprovalRequest`; the task pauses in `NEEDS_HUMAN` until approved/rejected via the API/dashboard. Approved actions execute once; rejected actions trigger replanning with the rejection context. Sensitive payment/profile fields also require approval.
- **Prompt-injection resistance** — page content (text, element names, links) is explicitly wrapped and labeled as untrusted data in every prompt; system instructions forbid following page-embedded instructions. Observation text is capped and actions remain policy/schema validated.
- **Secret redaction** — API key values, authorization headers and sensitive keys are redacted in logs, traces and API approval responses; password input values are masked in stored actions/observations.

## Database

SQLAlchemy async models (`app/database/models.py`), SQLite for local/tests and PostgreSQL for compose, with JSON (JSONB on PostgreSQL) columns:

- `tasks` — objective, status, start URL, config, criteria, plan, state, result, error/failure category, model, timestamps
- `task_events` — ordered trace events per task (observation, plan, decision, action, verification, failure, recovery, approval, budget, final, status)
- `llm_calls` — per-call provider/model, token usage, cost, latency, status/error
- `approval_requests` — proposed action payload, reason, status, resolution note, timestamps
- `benchmark_runs` / `benchmark_results` — trial outcomes, metrics, judge details, summaries

Alembic migrations live in `backend/alembic/` (initial schema autogenerated). The app also creates tables on startup for convenient local development.

## API surface

- `GET /api/health`, `GET /api/config`, `GET /api/metrics`
- `POST /api/tasks`, `GET /api/tasks`, `GET /api/tasks/{id}`, `POST /api/tasks/{id}/cancel`
- `GET /api/tasks/{id}/events`, `GET /api/tasks/{id}/events/stream` (SSE), `GET /api/tasks/{id}/metrics`, `GET /api/tasks/{id}/browser`, `GET /api/tasks/{id}/artifacts/{path}`
- `GET /api/approvals`, `GET /api/tasks/{id}/approvals`, `POST /api/approvals/{id}/resolve`
- `GET /api/benchmarks`, `POST /api/benchmarks/run`, `GET /api/benchmarks/runs`, `GET /api/benchmarks/runs/{id}`

## Dashboard

React + TypeScript + Vite + Tailwind single-page app (`frontend/`):

- Tasks: submission form with examples, task list, live detail view with SSE + polling fallback, screenshots, DOM element list, plan, criteria, metrics, approval UI, result/error cards, expandable trace events.
- Benchmarks: selectable definitions, trials, start run, run history, summary KPIs, per-benchmark and per-trial results with judge reasons.
- Metrics: global KPIs, status breakdown, token/cost accounting, latest benchmark summary.

FastAPI serves the built `frontend/dist` at `/`; in development Vite proxies `/api` to port 8000.

## Concurrency / scaling notes

The worker processes queued tasks sequentially (`TaskWorker`), which makes browser and SQLite behavior deterministic. The data model and queue boundary allow adding concurrency later (multiple workers / task-level locking). Paused approval tasks keep their browser context open in the worker process; after a process restart, resuming a task re-opens the start URL in a fresh context before executing the approved action.
