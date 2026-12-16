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
3. Observe the browser (DOM snapshot, interactive refs, page text, screenshot). The observation after the previous action is reused as the next iteration's observation (unless fresh observation is required, e.g. after a safe-state reset), cutting duplicate captures/screenshots roughly in half. Element refs are preserved across observations for persistent DOM nodes.
4. Create or revise the plan if needed (LLM planner; success criteria are fixed once created/provided). Optional model escalation routes initial planning/routine decisions to the default model and replanning/recovery decisions to `LLM_ESCALATION_MODEL` when configured (disabled by default).
5. Obtain the next action:
   - normal: LLM `DecisionMaker` returns validated action + optional expected-outcome assertions; prompt observation uses main-content extraction (header/nav/footer chrome omitted), stable refs and a compact textual state summary; event data records model/tier used;
   - after human approval: the approved action payload is loaded/decrypted from its approval record by ID and executed directly (raw action not stored in task state);
   - after human input: guidance is included as authoritative operator context and the plan is revised before continuing.
6. Validate safety policy (allowlist, approval-required actions, sensitive fields).
7. Execute via Playwright controller (`navigate`, `click`, `fill`, `select`, `press`, `scroll`, `wait`, `back`, `save_results`) or handle `finish` / `request_human`.
8. Observe resulting state and run verification:
   - action-specific checks (e.g. HTTP status for navigation, input read-back for fills, selected option read-back for selects, state transition/assertions for clicks, persisted count for `save_results`);
   - LLM-supplied expected-outcome assertions;
   - for `finish`: task-level success criteria against page, extracted data, saved results and final result.
9. Update memory (completed steps, retries, failures, recent actions, verifications) and emit events.
10. On failure: classify failure category, consult recovery engine, apply bounded strategy, continue or terminate safely.
11. Cancellation: `POST /api/tasks/{id}/cancel` sets status `CANCELLED`, cancels the active task coroutine (interrupting in-flight LLM/browser work), closes the browser context, and leaves cancelled tasks terminal. Worker startup reconciles stale `PLANNING/RUNNING/VERIFYING` tasks to `FAILED / INTERNAL_ERROR`; shutdown marks in-flight tasks interrupted.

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
- approval state: `pending_approval`, `approved_approval_id`, `approval_history`, `rejection_context`, `paused_at`
- human-in-the-loop state: `pending_human_request`, `human_guidance`, `human_reason`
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
- token usage (prompt/completion/total) is read from the provider response and cost is computed from configured per-million-token rates (`Pricing`), with optional per-model pricing for the escalation model.
- `complete(..., model=...)` supports per-call model selection; `ModelPolicy` (`app/models/routing.py`) deterministically routes replans/recovery decisions to `LLM_ESCALATION_MODEL` when configured (empty = disabled).

Every successful call is persisted in `llm_calls` (actual model/provider) and accumulated in task state; failed calls are recorded with status `error`; `/api/metrics` reports usage by model.

## Browser layer

- `BrowserManager` owns the Playwright Chromium browser and one context/page per task (isolated storage). Contexts are kept alive while a task awaits human approval and closed on terminal/cancel states.
- `BrowserController` provides explicit-timeout operations: `goto`, `click`, `fill`, `select`, `press`, `scroll`, `wait`, `back`, screenshot and read-back helpers.
- `Observer` injects deterministic `data-lp-ref="eN"` refs onto visible interactive elements, preserving refs for persistent DOM nodes across observations and allocating new refs for new elements. It captures URL, title, headings, main-content page text (page chrome omitted, truncated to `MAX_OBSERVATION_CHARS`), interactive elements (ref, role, name, value, type, href, checked), and a viewport screenshot stored under `ARTIFACTS_DIR/<task_id>/`.
- Browser-context routing blocks main-frame navigation requests outside the allowlist; post-navigation landing checks clear the page and raise `SAFETY_VIOLATION` if a redirect escapes the allowlist.
- Actions reference elements by observation ref, not raw selectors. Click/press/fill/select/upload read back results for verification.
- Downloads are captured under `ARTIFACTS_DIR/<task_id>/downloads/` with size limits/metadata; uploads only select basenames from `UPLOADS_DIR` and require approval. Dialogs are handled via per-page listeners (alert accepted; confirm/prompt dismissed unless action requests `dialog_action: accept`, which requires approval) and recorded in task state.
- Observations traverse open shadow roots and child iframes (namespaced refs `f1_eN` mapped to frames) and include a tabs list; controller actions can switch/close tabs with allowlist landing checks.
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
- return to the last known safe URL once if replans/retries are exhausted (invalidates cached observation);
- `request_human` creates a persisted `HumanInputRequest`, pauses in `NEEDS_HUMAN` keeping browser context for resume, and can be resolved with operator guidance (sets `needs_replan`, appends `human_guidance`, requeues); cancellation marks pending human requests cancelled;
- stop immediately for `BUDGET_EXCEEDED`, `SAFETY_VIOLATION`, `CONTEXT_LIMIT`, or unrecoverable failures.
- Worker startup crash recovery marks tasks left in active statuses as `FAILED / INTERNAL_ERROR` with a `final` event.

## Safety controls

- **Domain allowlist** — navigation and link clicks to hosts outside `ALLOWED_DOMAINS` are blocked (`SAFETY_VIOLATION`). Navigation requests are also guarded at the browser-context level, and every landing page is validated after navigation/redirects; if a redirect escapes the allowlist the page is cleared and `SAFETY_VIOLATION` stops the task before any observation/action.
- **Approval checkpoints** — clicks/presses whose accessible element name matches `SENSITIVE_ACTION_PATTERNS` (purchase, checkout, delete, send, publish, transfer, password/security changes), uploads, and accepting confirm dialogs create a persisted `ApprovalRequest`; the task pauses in `NEEDS_HUMAN` until approved/rejected via the API/dashboard. Approval requests have `kind` = `action` or `plan`. Approved actions execute once; human can edit fill values/navigate URLs before approval (validated + re-encrypted); rejected actions trigger replanning with the rejection context; plan approvals can be edited/approved or rejected (stops task before actions). Sensitive payment/profile fields also require approval.
- **Prompt-injection resistance** — page content (text, element names, links) is explicitly wrapped and labeled as untrusted data in every prompt; system instructions forbid following page-embedded instructions. Observation text is capped and actions remain policy/schema validated.
- **Secret redaction** — API key values, authorization headers and sensitive keys are redacted in logs, traces and API approval responses; password input values are masked in stored actions/observations.
- **Approval payload protection** — task state stores only `approved_approval_id`; approval action payloads can be encrypted at rest with a Fernet key (`APP_ENCRYPTION_KEY`) and are decrypted only in memory during execution. API responses decrypt and redact values.
- **API auth & headers** — optional `API_AUTH_TOKEN` requires Bearer/`X-API-Key` on `/api/*` (except `/api/health`) or `api_key` query for SSE; responses include nosniff/frame/referrer/permissions/CSP headers. See [SECURITY.md](./SECURITY.md).

## Database

SQLAlchemy async models (`app/database/models.py`), SQLite for local/tests and PostgreSQL for compose, with JSON (JSONB on PostgreSQL) columns:

- `tasks` — objective, status, start URL, config, criteria, plan, state, result, error/failure category, model, timestamps
- `task_events` — ordered trace events per task (observation, plan, decision, action, verification, failure, recovery, approval, budget, final, status)
- `llm_calls` — per-call provider/model, token usage, cost, latency, status/error
- `approval_requests` — kind (action/plan), proposed action or plan payload (optionally encrypted envelope), reason, status, resolution note, timestamps
- `human_input_requests` — reason, page context snapshot, status PENDING/RESOLVED/CANCELLED, operator guidance, timestamps
- `tasks` includes worker lease fields `claimed_by`, `heartbeat_at`, `lease_expires_at` (atomic claims, heartbeats, stale-lease recovery)
- `benchmark_runs` / `benchmark_results` — trial outcomes, metrics, judge details, summaries

Alembic migrations live in `backend/alembic/` (initial schema autogenerated). The app also creates tables on startup for convenient local development.

## API surface

- `GET /api/health`, `GET /api/config`, `GET /api/metrics`
- `POST /api/tasks`, `GET /api/tasks`, `GET /api/tasks/{id}`, `POST /api/tasks/{id}/cancel`
- `POST /api/tasks/{id}/pause`, `POST /api/tasks/{id}/resume`, `POST /api/tasks/{id}/step`
- `GET /api/tasks/{id}/events`, `GET /api/tasks/{id}/events/stream` (SSE), `GET /api/tasks/{id}/metrics`, `GET /api/tasks/{id}/browser`, `GET /api/tasks/{id}/artifacts/{path}`
- `GET /api/approvals`, `GET /api/tasks/{id}/approvals`, `POST /api/approvals/{id}/resolve`
- `GET /api/human-requests`, `GET /api/tasks/{id}/human-requests`, `POST /api/human-requests/{id}/resolve`
- `GET /api/benchmarks`, `POST /api/benchmarks/run`, `GET /api/benchmarks/runs`, `GET /api/benchmarks/runs/{id}`, `GET /api/benchmarks/compare?run_ids=...`, `GET /api/benchmarks/runs/{id}/export`

## Dashboard

React + TypeScript + Vite + Tailwind single-page app (`frontend/`):

- Tasks: submission form with examples, task list, live detail view with SSE + polling fallback, screenshots, DOM element list, plan, criteria, metrics, approval UI, human guidance resume UI + history, result/error cards, expandable trace events.
- Benchmarks: selectable definitions (17), trials, run history, summary KPIs with confidence intervals, per-benchmark and per-trial results, multi-run comparison matrix, run export JSON, budget overrides.
- Human control UI: plan approval editor (plan steps + criteria), editable action JSON approval, pause/resume/step controls.
- Metrics: global KPIs, status breakdown, token/cost accounting, usage by model, latest benchmark summary.
- Auth: token prompt when API authentication is enabled; stores token locally and sends it on API/SSE requests.

FastAPI serves the built `frontend/dist` at `/`; in development Vite proxies `/api` to port 8000.

## Concurrency / scaling notes

The worker (`TaskWorker`) runs `WORKER_CONCURRENCY` consumer loops (default 1) sharing an asyncio queue and DB polling with atomic `UPDATE ... WHERE claimed_by IS NULL` claims. Each active task runs in a tracked child coroutine with a heartbeat task renewing `lease_expires_at`; claims are cleared on terminal/paused states. Stale active tasks or expired claims are recovered by lease-aware housekeeping without affecting live workers; graceful shutdown cancels and marks only its own in-flight tasks interrupted. Paused approval/human-input/plan/step tasks keep browser context open in the worker process; after restart resuming recreates context at the start URL. SQLite supports small concurrency values locally; PostgreSQL is recommended for multi-process deployments.
