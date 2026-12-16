# Cost Analysis

## Cost model

LoopPilot accounts for actual measured model usage from each provider response (`usage.prompt_tokens`, `usage.completion_tokens`, `usage.total_tokens`). Estimated cost per call:

```
cost = (prompt_tokens / 1,000,000) * LLM_INPUT_COST_PER_MTOK
     + (completion_tokens / 1,000,000) * LLM_OUTPUT_COST_PER_MTOK
```

Rates are configuration (`LLM_INPUT_COST_PER_MTOK`, `LLM_OUTPUT_COST_PER_MTOK`) in `.env`, so they can be matched to the actual provider/model pricing (including changing rates) without code changes. `.env.example` defaults are placeholders for DeepSeek-style pricing and should be updated to match your provider contract.

Optional model escalation (`LLM_ESCALATION_MODEL`, disabled by default) has its own rate configuration (`LLM_ESCALATION_INPUT_COST_PER_MTOK`, `LLM_ESCALATION_OUTPUT_COST_PER_MTOK`, defaulting to base rates if unset). The provider applies the pricing rate matching the model used for each call.

Everything is persisted:

- `llm_calls` rows per task/purpose (`plan`, `replan`, `decide`) with tokens, cost, latency, model/provider and success/error status;
- task `state.usage` aggregates prompt/completion/total tokens, cost and call count;
- `/api/metrics` reports total tokens, total cost, average cost per task, cost per successful task, total LLM calls, and `model_usage` grouped by provider/model (calls, error calls, tokens, cost);
- benchmark results store per-trial tokens/cost and run summaries compute averaged and per-successful-task cost.

Costs shown in the dashboard are estimates derived from measured token usage and configured rates. Nothing is fabricated or projected as savings.

## Test harness costs

The automated offline test suite uses a scripted provider, not the real API. Its synthetic usage (`100` prompt + `50` completion tokens per call at the test provider's pricing) only validates the accounting math; it is not real provider spend.

For example, the scripted integration test `test_search_task_completes_with_verification_and_usage` verifies:

- 4 LLM calls (1 plan + 3 decisions),
- 600 total tokens (400 prompt + 200 completion),
- each scripted response reports synthetic usage of 100 prompt + 50 completion tokens with a synthetic cost of `$0.000245`; the test asserts positive accumulated cost and 4 persisted `llm_calls` rows, while the provider unit test separately verifies the pricing formula `(1000/1e6 × $1) + (500/1e6 × $2) = $0.002` on a mocked real-provider response.

## Cost optimization strategies implemented

- **Deterministic engine outside the LLM** — loop control, budget checks, policy, verification, recovery and metrics use code, not LLM calls. A failed policy/verification check does not call the model just to decide policy.
- **Compact observation** — main-content text extraction strips header/nav/footer chrome, interactive element refs + headings + capped visible text (`MAX_OBSERVATION_CHARS`, default 6000) are sent; post-action observations are reused instead of re-captured each iteration; element refs are stable across observations; prompt state summary is compact text; screenshots are evidence artifacts, not sent to a vision model.
- **Bounded context** — recent action/failure/verification lists are trimmed (`MAX_HISTORY_ITEMS`, failure cap, saved-result preview cap); full saved results stay in state, not repeatedly resent in full.
- **One plan, revised only when needed** — replanning happens only after bounded retry exhaustion, not every iteration.
- **Bounded loops** — per-action retries, plan revisions, safe-state resets, max iterations, max duration, max tokens and max cost prevent runaway spend. `BUDGET_EXCEEDED` stops execution before another LLM call.
- **Provider/model configurability** — swap models via `.env` and compare measured cost per successful task with the same benchmark suite; optional deterministic escalation uses the stronger model only for replans/recovery decisions (never for routine successful steps), and usage/cost is reported per model.
- **Benchmark cost controls/statistics** — per-run `budget_overrides` cap task budgets; summaries include cost std-dev, failure categories and Wilson confidence intervals so cost per successful task can be compared across multiple runs/models.
- **No hidden extrapolation** — actual measured usage is recorded per call and rolled up; failed LLM calls are logged too.

## Measuring live cost

1. Set accurate per-million-token rates in `.env`.
2. Run the benchmark suite (e.g., 1 trial then 3 trials) and read `/api/benchmarks/runs/<run_id>` summary:
   - `total_cost_usd`, `avg_cost_usd`, `cost_per_successful_task_usd`, `total_tokens`, `avg_iterations`, `success_rate`.
3. Compare runs across models/configurations using `success_rate` alongside cost. A cheaper model that produces more failed or falsely-completed tasks is worse on cost per successful task.
4. Infrastructure costs (browser/container compute, database) should be tracked separately from model spend; they are not mixed into the model cost figures above.

Live results are not yet recorded: the baseline live run attempt on 2026-12-15 failed at the provider with HTTP 401 (invalid API key), producing zero tokens and $0 measured cost. Those auth-failed trials are not performance/cost results. Fix credentials and rerun the benchmarks; see [EVALUATION.md](./EVALUATION.md#live-model-results) for the result table to fill from the measured run summary.
