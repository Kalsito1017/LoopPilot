# LoopPilot Implementation Plan & Status

Original project plan: [LoopPilot.md](./LoopPilot.md).

## Phase 1 — Foundation ✅
- [x] Repository initialized (git, root layout, `.gitignore`, `.env.example`)
- [x] Python backend with FastAPI, Pydantic, SQLAlchemy async, Alembic migration
- [x] Structured JSON logging with secret redaction
- [x] Playwright/Chromium browser controller + DOM observer
- [x] Deterministic fixture website

## Phase 2 — Autonomous Execution Loop ✅
- [x] Task manager with statuses and validation
- [x] Planner with structured plan + hybrid success criteria
- [x] Decision maker with validated structured actions and expected outcomes
- [x] OpenAI-compatible provider abstraction (DeepSeek/OpenCode Go/OpenRouter/OpenAI; JSON + tool structured modes, tool calling, retries, token accounting)
- [x] Agent orchestrator implementing Observe → Think → Act → Verify loop
- [x] Structured execution memory/state and event trace
- [x] Background worker + SSE live stream

## Phase 3 — Reliability ✅
- [x] Machine-checkable verification engine + criteria schema validation
- [x] Failure classification categories
- [x] Bounded recovery engine (retry, reinspect, replan, safe-state reset, human, stop)
- [x] Iteration/retry/duration/token/cost/consecutive-failure budgets
- [x] Safety policy: domain allowlist, sensitive actions approval checkpoints, secret redaction, prompt-injection boundaries
- [x] Human approval pause/resume/reject flow
- [x] Missing element, conflicting info, failed form, unexpected redirect fixture scenarios

## Phase 4 — Observability ✅
- [x] Persistent execution traces (task events, LLM calls, approvals)
- [x] Token accounting and actual cost calculation from measured usage
- [x] Task duration/history/metrics API, aggregate KPIs
- [x] Repeatable benchmark harness with 10 definitions, outcome judge, persisted runs/results, summary metrics
- [x] Automated unit + integration tests

## Phase 5 — Dashboard ✅
- [x] React + TypeScript + Vite + Tailwind dashboard
- [x] Task submission, task list, live trace (SSE + polling fallback)
- [x] Browser screenshot/DOM state, plan, criteria, metrics, final result/error explanations
- [x] Human approval approve/reject UI
- [x] Benchmarks page with selectable suite, trials, runs, per-benchmark/per-trial results
- [x] Metrics/KPI page
- [x] Served by FastAPI; Dockerfile + docker-compose (PostgreSQL + backend + fixture)

## Phase 6 — Optimization & Evaluation 🟡
- [x] Cost/efficiency mechanisms: main-content observation extraction, stable element refs, post-action observation reuse, compact prompt state, capped history, budgets, deterministic loop, optional model escalation for replans/recovery
- [x] Evaluation harness, docs, failure analysis, cost analysis
- [x] Prompt-injection fixture + `B11_prompt_injection` benchmark + deterministic guardrail tests + full scripted coverage for all 11 benchmarks
- [x] Resumable `request_human` with human guidance, crash recovery for stuck active tasks, mid-step cancellation
- [x] CI workflow (lint/type, tests, migrations + Postgres, Docker build) and security hardening (optional API auth, approval payload encryption, security headers, non-root Docker, prompt-injection defenses)
- [x] Automated offline verification incl. scripted-provider end-to-end trials
- [ ] Live-model benchmark trials + recorded real-world results in `docs/EVALUATION.md`
  (baseline attempt on 2026-12-15 failed with provider HTTP 401 invalid API key before any tokens/cost; live results pending valid credentials — run `POST /api/benchmarks/run` and record measured summary)
- [ ] Optional follow-up tuning based on measured live runs

## Definition of Done progress
- [x] Accepts natural-language tasks
- [x] Creates executable plans
- [x] Controls a real Chromium browser
- [x] Operates through an autonomous execution loop
- [x] Verifies actions instead of assuming success
- [x] Detects unexpected states
- [x] Recovers from supported failures
- [x] Bounded retries and execution budgets
- [x] Stops safely
- [x] Records complete execution traces
- [x] Calculates actual model costs from measured usage
- [x] Repeatable benchmark tests
- [x] Functional dashboard
- [ ] Documented real-world evaluation results (harness + automated results done; live run pending valid credentials — baseline attempt returned HTTP 401)

## Follow-up batches — implemented (2026-12-16)

### Batch 2 — Browser capability pack ✅
- [x] Downloads captured under task artifacts with size limits, metadata and verification assertions (`download_count_at_least`, `download_filename_contains`, `download_file_exists`)
- [x] Uploads from controlled `UPLOADS_DIR` with approval requirement, read-back verification and traversal safety
- [x] JavaScript dialog capture/handling (`alert` auto-accepted; `confirm`/`prompt` default dismiss or `dialog_action` accept with approval) + `dialog_seen` assertion
- [x] Iframe observation/actions with namespaced refs (`f1_eN`) and frame-aware verification; open shadow DOM observation/actions
- [x] Tabs/popups tracking, `switch_tab`/`close_tab` actions, observation tab list and allowlist checks

### Batch 3 — Human control ✅
- [x] Plan approval before execution (`require_plan_approval`) with editable plan steps/success criteria on approval and rejection stop
- [x] Manual pause/resume (`POST /api/tasks/{id}/pause|resume`) and single-step mode (`step_mode`) pausing after each iteration
- [x] Editable action approvals (validated `fill.value` / `navigate.url` edits) with encrypted payload update and audit history
- [x] Dashboard controls and editable approval UI; migration `0003_approval_kind`

### Batch 4 — Richer evaluation & statistics ✅
- [x] New benchmarks B12–B17 (downloads, iframe+shadow form, dialogs, multi-tab, upload approval, transient 503 recovery) → 17 total, all scripted-covered
- [x] Statistics: 95% Wilson confidence intervals, variance/std, failure-category breakdowns, per-benchmark CIs
- [x] Comparison API `GET /api/benchmarks/compare?run_ids=...`, JSON export endpoint, dashboard comparison matrix + export button, benchmark budget overrides

### Batch 5 — Concurrent workers ✅
- [x] Configurable worker pool (`WORKER_CONCURRENCY`, `WORKER_LEASE_SECONDS`, `WORKER_POLL_INTERVAL_SECONDS`)
- [x] Atomic DB claims + lease heartbeats + lease-aware stale task recovery + cleanup of expired created claims; migration `0004_worker_leases`
- [x] Cross-worker cancellation/shutdown safety; concurrency/claim/lease tests

### Batch 1 — live results status
- [ ] Still pending valid provider credentials (baseline attempt returned HTTP 401 invalid API key, 0 tokens/$0 cost). Re-run `POST /api/benchmarks/run {"trials": 1}` then final 3-trial run and record in `docs/EVALUATION.md`.
