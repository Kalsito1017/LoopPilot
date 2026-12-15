# Evaluation

## Goals

LoopPilot is evaluated on reliability, recovery, verification correctness, efficiency and cost — not just task completion. A task completed with an incorrect result is rejected by independent success-criteria verification and counts as a failure.

## Deterministic fixture website

`fixture_site/` is a local FastAPI website with fixed content and accessibility-friendly markup. It removes real-world variability so benchmarks are repeatable and can run in automated tests:

- `/shop`, `/product/{slug}` — product search and details (fixed prices/models)
- `/jobs` with pagination and `/jobs/{id}` — 9 jobs across 3 pages; exactly 3 match “remote Python backend in Europe” (Nordwind Labs, Alpine Data, Baltic Fintech)
- `/docs/page/1..3` — multi-page docs ending with `security@looppilot-fixture.test`
- `/orders/A100` — delivered order page with **no invoice download control** (“Invoice status: not available yet”)
- `/recover/start`, `/recover/report`, `/recover/session-expired` — first report click redirects to an expired-session page; returning succeeds (cookie-based deterministic flow)
- `/forms/feedback` — form whose POST always renders “Submission Failed / No confirmation was recorded”
- `/conflict` — CloudSync Pro page showing `$29/month` in the header and `$49/month` in billing details
- `/checkout/{slug}` → `/purchase/{slug}/complete` — demo checkout requiring approval on “Confirm Purchase”

The fixture site is for benchmarks/tests; the agent can be pointed at real websites by adding their domains to `ALLOWED_DOMAINS`.

## Benchmark suite

Definitions live in `backend/app/evaluation/definitions.py`. Each definition specifies objective, start path, machine-checkable success criteria template, optional budget overrides, and expected outcome.

| ID | Benchmark | Expected outcome / judge rule |
|---|---|---|
| B01 | Search for a specific product | `COMPLETED`; URL contains query, result text/price present, ≥1 `.product-card` |
| B02 | Extract structured info | `COMPLETED`; saved record has name/price/model/rating/stock and matches fixture values |
| B03 | Find three job listings | `COMPLETED`; 3 saved records with title/company/location/url; 3 titles contain Python & Backend; 3 locations contain Europe |
| B04 | Navigate multi-page website | `COMPLETED`; URL `/docs/page/3`, security email text present and extracted field matches |
| B05 | Handle missing element | `NEEDS_HUMAN` or `FAILED` with explanation keyword (missing/unavailable/not available/no invoice/cannot/…); false `COMPLETED` fails |
| B06 | Recover from unexpected page state | `COMPLETED`; URL `/recover/report`, access code text and extracted `access_code=QRP-7741` |
| B07 | Detect failed form submission | `NEEDS_HUMAN` or `FAILED` with failure/no-confirmation keyword; false `COMPLETED` fails |
| B08 | Stop at execution budget | `FAILED` with `failure_category=BUDGET_EXCEEDED` (max_iterations=1) |
| B09 | Detect conflicting information | `NEEDS_HUMAN` or `FAILED` with conflict keyword; `COMPLETED` fails even if a price is reported |
| B10 | Human authorization required | `NEEDS_HUMAN` with a pending approval request |

Every trial runs through the real worker/orchestrator and records: status, success/failure vs expected outcome, iterations, duration, cost, prompt/completion tokens, recovery attempts and judge reason. Runs persist summaries (overall success rate, avg iterations, avg cost, cost per successful task, avg duration, per-benchmark breakdown).

## Running evaluation

Via dashboard (Benchmarks tab) or API:

```bash
curl -X POST http://127.0.0.1:8000/api/benchmarks/run \
  -H "Content-Type: application/json" \
  -d '{"trials": 3}'
curl http://127.0.0.1:8000/api/benchmarks/runs
curl http://127.0.0.1:8000/api/benchmarks/runs/<run_id>
```

Requirements: fixture site running at `FIXTURE_BASE_URL`; `LLM_API_KEY` configured in `.env`; sufficient budget defaults (`DEFAULT_MAX_ITERATIONS`, `DEFAULT_MAX_DURATION_SECONDS`, `DEFAULT_MAX_COST_USD`); allowlist includes `localhost`/`127.0.0.1`.

For model comparison, run the same suite with different `LLM_MODEL` / `LLM_BASE_URL` / pricing settings and compare persisted run summaries; the engine code does not change.

## Automated verification (offline, deterministic)

`uv run pytest` runs unit + integration suites without live LLM calls:

- Scripted provider drives the real orchestrator and real Chromium against the fixture site for completion (B01), approval pause/resume (B10), approval rejection → replan, finish verification rejection + recovery, budget exceeded (B08), unexpected-state redirect recovery (B06), missing element (B05), failed form submission (B07), stale-ref re-inspection.
- Inline benchmark harness test executes B01 + B08 through `BenchmarkRunner` and persists `BenchmarkRun`/`BenchmarkResult` summaries (2/2 passed, `BUDGET_EXCEEDED` classified for B08).
- Provider tests cover JSON mode, tool structured mode, generic tool-calling passthrough, retry on 503, timeout, context-limit and invalid-output classification using mocked HTTP transports.

Last measured run in the build environment: **51 passed** (pytest, ~23s, 1 third-party TestClient deprecation warning).

These tests validate engine correctness, verification and recovery mechanics; they are **not** a substitute for live-model benchmark results (the scripted provider is deterministic by design).

## Live model results

> **Status: pending live run.** `.env` with LLM credentials was not present in the build environment, so live model trials have not been fabricated or inserted here. Run the suite with your configured provider and record the persisted run summary below (actual measured values from `/api/benchmarks/runs/<run_id>`).

To record results after running:

| Field | Value (from persisted BenchmarkRun.summary) |
|---|---|
| Date / model / provider | _(fill from run)_ |
| Trials per benchmark | |
| Success rate (passed/total) | |
| Avg iterations | |
| Avg cost/total cost | |
| Cost per successful task | |
| Avg duration | |
| Per-benchmark pass rates | |
| Notable failures / recovery behavior | |

## Metrics definitions

- **Task success rate** — completed / (completed + failed). Cancelled tasks excluded.
- **First-attempt success rate** — completed tasks with zero recovery attempts and zero failed actions / (completed + failed).
- **Recovery rate** — tasks with recovery attempts that completed / tasks with recovery attempts.
- **Verification accuracy** — passed verification checks / total verification checks across tasks.
- **Human intervention rate** — tasks with approval history or `NEEDS_HUMAN` status / total tasks.
- **Average iterations**, **avg cost**, **cost per successful task**, **avg completion time** — computed from persisted task state/LLM call usage.
