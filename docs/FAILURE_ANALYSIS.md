# Failure Analysis

## Failure classification

Every failure path records a category (`app/domain.py`):

| Category | Typical sources | Recovery behavior |
|---|---|---|
| `MODEL_ERROR` | provider 4xx/5xx, invalid structured output, provider key missing | bounded retry/replan, then stop or human |
| `BROWSER_ERROR` | Playwright action/observation errors | re-inspect/re-observe within retry budget |
| `NETWORK_ERROR` | navigation/request network errors, provider transport failures | retry bounded; otherwise replan/stop |
| `TIMEOUT` | browser timeout or LLM timeout | retry bounded; otherwise replan/stop |
| `INVALID_ACTION` | stale/missing element ref, malformed action/decision | re-inspect and re-select element; retry bounded |
| `VERIFICATION_FAILURE` | action effect/assertion/final success criteria not met | retry, replan, safe-state reset, then stop |
| `CONTEXT_LIMIT` | provider reports context length exceeded | stop immediately (no pointless retries) |
| `BUDGET_EXCEEDED` | iteration/duration/token/cost/consecutive-failure limit | stop immediately with category |
| `SAFETY_VIOLATION` | disallowed domain, external link outside allowlist, blocked policy | stop immediately; sensitive actions instead pause for approval |
| `INTERNAL_ERROR` | unexpected orchestrator exception, task interrupted by worker crash/restart/shutdown | mark task failed with redacted message and final event; startup reconciliation handles stale active tasks |

## Verification as failure detection

Actions are never considered successful merely because Playwright returned without an exception:

- navigation requires HTTP status 200–399 and no browser error page;
- fills read the value back from the input (password/sensitive inputs verify presence without logging value);
- selects read back selected values/labels;
- click/press require an expected-outcome assertion or an observable page-state transition;
- back requires URL change or assertions;
- `save_results` verifies persisted count;
- `finish` is rejected unless independent task criteria pass. A rejected finish is classified `VERIFICATION_FAILURE` and enters recovery; the task is **not** marked completed.

## Recovery strategies (bounded)

1. **RETRY** — verification/network/timeout/model failures retried with exponential backoff up to `max_retries_per_action`.
2. **REINSPECT** — invalid/stale refs or browser errors: re-observe current page so the next decision uses fresh refs.
3. **REPLAN** — after retries exhaust, revise plan (up to `max_plan_revisions`), preserving fixed success criteria and feeding failure/rejection context to planner.
4. **RETURN_TO_SAFE_STATE** — after replans/retries exhaust, navigate once back to last verified allowed URL.
5. **REQUEST_HUMAN** — explicit `request_human`, conflict/missing-info decisions, or human-oriented failures → `NEEDS_HUMAN` with persisted `HumanInputRequest` and kept browser context; operator guidance resumes/replans the task, cancellation marks request cancelled.
6. **STOP** — budget/safety/context-limit/unrecoverable exhausted failures → `FAILED` with explanation and category.

Cancellation interrupts the active task coroutine immediately (including an in-flight LLM call), closes the browser context, and leaves status `CANCELLED`. Worker shutdown marks in-flight tasks `FAILED / INTERNAL_ERROR`; startup marks any stale active tasks the same way.

Human approval rejection sets `needs_replan` with rejection context, so the agent must choose a different plan/action rather than silently retrying the rejected action. Approval wait time is excluded from duration budget by shifting the execution clock on resume.

## Verified failure scenarios (automated tests)

The integration suite exercises failure handling with real Chromium and deterministic scripted LLM responses:

- **Premature finish** — agent finishes on docs page 2; final criteria fail (`url_contains /docs/page/3`), finish rejected, failure/recovery events emitted, agent continues and completes after verification passes. Task remains not-completed until criteria pass.
- **Stale element ref** — `click e999` raises `INVALID_ACTION`; recovery chooses `REINSPECT`; next decision uses fresh refs and task completes.
- **Budget exceeded** — `max_iterations=1` executes exactly one action, then stops with `FAILED` / `BUDGET_EXCEEDED` without another LLM call.
- **Unexpected redirect** — clicking report link lands on “Session Expired” page; expected URL assertion fails (`VERIFICATION_FAILURE`), recovery retries; agent observes new page, clicks “Return to Report”, and completes with `QRP-7741`.
- **Missing element** — order page has no invoice control; agent calls `request_human` with explicit missing/unavailable reason; task is `NEEDS_HUMAN`, no result fabricated.
- **Failed form submission** — form fill read-backs pass; clicking Submit navigates to “Submission Failed”; agent detects failure and requests human with explanation rather than claiming confirmation.
- **Human authorization** — clicking “Confirm Purchase” creates a PENDING approval; task pauses in `NEEDS_HUMAN`; approval resumes and executes only the approved action once, then finishes after verification.
- **Benchmark judge** — B05/B07/B08/B09/B10 negative outcomes are judged by status/category/keywords; `COMPLETED`/success without evidence fails judging.
- **Provider errors** — mocked HTTP tests verify timeout/context-limit/invalid JSON classification and retry of 503.
- **Allowlist escape via redirect** — fixture redirect to an external host is blocked (`SAFETY_VIOLATION`) and the page is cleared to `about:blank` before observation.
- **Prompt injection** — injected external navigation and malicious link click are blocked (`SAFETY_VIOLATION`); a compromised false finish with attacker data is rejected by final verification and recovered to the honest answer.
- **Human input resume** — `request_human` keeps browser context; operator guidance causes replanning and successful completion; cancellation marks the request cancelled.
- **Worker crash/shutdown/cancel** — stale active tasks recovered on startup; shutdown marks in-flight task interrupted; cancel interrupts blocked LLM call and closes browser.
- **Encrypted approvals** — approval payload encrypted at rest, decrypts on resume, execution succeeds; API view redacts sensitive values.
- **Browser capability failures** — upload path traversal/missing file rejected as `INVALID_ACTION`; downloads exceeding size limit marked failed; dialog accept requires approval; dropped frames/tabs handled gracefully.
- **Plan/manual control** — edited plan/criteria rejection validation; plan rejection stops without executing actions; step/manual pause/resume; editable action payload validation rejects disallowed action changes and allowlist violations.
- **Transient error recovery** — first navigation HTTP 503 fails verification, recovery retries, second navigation completes with verified code (B17).
- **Concurrent worker recovery** — expired-lease tasks recovered; live-lease tasks untouched; atomic claim prevents duplicate execution; shutdown marks only own active tasks interrupted.

## Known limitations / residual risks

- Live-model behavior is non-deterministic; benchmarks measure it, but results depend on model quality and prompt adherence. No live model results are claimed without credentials and actual runs.
- Observation is DOM/text-first; visually obscured or canvas-only interfaces not represented in DOM may not be actionable.
- Real websites may use anti-bot measures, dynamic overlays or auth flows not modeled by fixtures; domain allowlist and budgets still bound behavior.
- Password/card fields require approval when sensitive; the demo does not implement credential vaulting.
- A paused approval or human-input task holds a browser context in the worker process; after a restart the controller recreates context at the start URL and resumes with persisted state/guidance.
- Single worker processes tasks sequentially; horizontal scaling needs a shared queue/worker locking design (startup reconciliation assumes a single worker).
- Live model benchmark results are pending valid provider credentials: the baseline attempt returned HTTP 401 before any LLM tokens/cost were generated. Concurrent workers with SQLite support small concurrency; multi-process production should use PostgreSQL.
- Screenshots are evidence only (no vision-model loop), keeping cost predictable but missing purely visual cues.
- Cost estimates depend on configured pricing matching the provider’s actual billing (including cache/discount tiers not modeled).
