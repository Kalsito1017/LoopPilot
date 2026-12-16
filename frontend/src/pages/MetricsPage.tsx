import type { Metrics } from "../types";
import { StatusBadge } from "../components/StatusBadge";

function pct(value: number | undefined): string {
  if (!value) return "0%";
  return `${(value * 100).toFixed(1)}%`;
}

function formatCost(value: number | undefined): string {
  if (!value) return "$0.000000";
  return `$${value.toFixed(6)}`;
}

function formatDuration(ms: number | undefined): string {
  if (!ms) return "0s";
  const seconds = ms / 1000;
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  return `${Math.floor(seconds / 60)}m ${Math.round(seconds % 60)}s`;
}

const STATUS_ORDER = ["CREATED", "PLANNING", "RUNNING", "VERIFYING", "COMPLETED", "FAILED", "NEEDS_HUMAN", "CANCELLED"];

export function MetricsPage({ metrics }: { metrics: Metrics | null }) {
  if (!metrics) {
    return <div className="card p-6 text-sm text-slate-400">Loading metrics…</div>;
  }
  const kpis: Array<[string, string, string]> = [
    ["Task success rate", pct(metrics.success_rate), `${metrics.completed} completed / ${metrics.failed} failed`],
    [
      "First-attempt success",
      pct(metrics.first_attempt_success_rate),
      "completed without recovery or failed actions",
    ],
    [
      "Recovery rate",
      pct(metrics.recovery_rate),
      `${metrics.recovered_tasks} recovered tasks · ${metrics.recovery_attempts_total} attempts`,
    ],
    [
      "Verification accuracy",
      pct(metrics.verification_accuracy),
      `${metrics.verification_passed}/${metrics.verification_checks} checks passed`,
    ],
    [
      "Human intervention rate",
      pct(metrics.human_intervention_rate),
      "tasks needing approval or human input",
    ],
    ["Average iterations", metrics.avg_iterations.toFixed(2), "per executed task"],
    ["Cost per successful task", formatCost(metrics.cost_per_successful_task_usd), "measured model spend"],
    ["Avg completion time", formatDuration(metrics.avg_completion_time_ms), "completed tasks"],
  ];

  const latest = metrics.latest_benchmark;
  const latestSummary = latest?.summary || {};

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {kpis.map(([label, value, detail]) => (
          <div key={label} className="card p-4">
            <div className="panel-title">{label}</div>
            <div className="mt-2 text-2xl font-semibold text-slate-100">{value}</div>
            <div className="mt-1 text-xs text-slate-500">{detail}</div>
          </div>
        ))}
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <div className="card p-4">
          <h3 className="text-sm font-semibold text-slate-200">Tasks by status</h3>
          <div className="mt-3 space-y-2">
            {STATUS_ORDER.map((status) => {
              const count = metrics.status_counts[status] || 0;
              const total = metrics.total_tasks || 1;
              return (
                <div key={status} className="flex items-center gap-3">
                  <div className="w-28 shrink-0">
                    <StatusBadge status={status} />
                  </div>
                  <div className="h-2 flex-1 overflow-hidden rounded-full bg-slate-800">
                    <div
                      className="h-full rounded-full bg-sky-500/70"
                      style={{ width: `${Math.min(100, (count / total) * 100)}%` }}
                    />
                  </div>
                  <span className="w-8 text-right text-xs text-slate-400">{count}</span>
                </div>
              );
            })}
          </div>
        </div>

        <div className="card p-4">
          <h3 className="text-sm font-semibold text-slate-200">Token & cost accounting</h3>
          <dl className="mt-3 grid grid-cols-2 gap-3 text-sm">
            <div>
              <dt className="text-xs text-slate-500">Total tasks</dt>
              <dd className="text-lg font-semibold text-slate-100">{metrics.total_tasks}</dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500">LLM calls</dt>
              <dd className="text-lg font-semibold text-slate-100">{metrics.total_llm_calls}</dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500">Prompt tokens</dt>
              <dd className="font-mono text-slate-200">{metrics.total_prompt_tokens.toLocaleString()}</dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500">Completion tokens</dt>
              <dd className="font-mono text-slate-200">{metrics.total_completion_tokens.toLocaleString()}</dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500">Total tokens</dt>
              <dd className="font-mono text-slate-200">{metrics.total_tokens.toLocaleString()}</dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500">Total measured cost</dt>
              <dd className="font-mono text-emerald-300">{formatCost(metrics.total_cost_usd)}</dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500">Browser actions</dt>
              <dd className="font-mono text-slate-200">{metrics.total_browser_actions}</dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500">Avg cost / task</dt>
              <dd className="font-mono text-slate-200">{formatCost(metrics.avg_cost_usd)}</dd>
            </div>
          </dl>
          <p className="mt-3 text-[11px] leading-relaxed text-slate-500">
            Costs are calculated from actual token usage reported by the provider and the configured
            per-million-token rates. They are estimates based on measured usage, never invented.
          </p>
        </div>
      </div>

      <div className="card p-4">
        <h3 className="text-sm font-semibold text-slate-200">Usage by model</h3>
        {metrics.model_usage && metrics.model_usage.length > 0 ? (
          <div className="mt-3 overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="text-slate-500">
                <tr>
                  <th className="py-1.5 pr-3 font-medium">Model (provider)</th>
                  <th className="py-1.5 pr-3 font-medium">Calls</th>
                  <th className="py-1.5 pr-3 font-medium">Tokens</th>
                  <th className="py-1.5 font-medium">Cost</th>
                </tr>
              </thead>
              <tbody>
                {metrics.model_usage.map((entry) => (
                  <tr key={`${entry.provider}:${entry.model}`} className="border-t border-slate-800/70">
                    <td className="py-1.5 pr-3 text-slate-300">
                      {entry.model}
                      <span className="ml-2 text-[10px] text-slate-500">{entry.provider}</span>
                    </td>
                    <td className="py-1.5 pr-3 font-mono text-slate-300">
                      {entry.calls}
                      {entry.error_calls > 0 && (
                        <span className="ml-1 text-rose-400">({entry.error_calls} err)</span>
                      )}
                    </td>
                    <td className="py-1.5 pr-3 font-mono text-slate-300">{entry.total_tokens.toLocaleString()}</td>
                    <td className="py-1.5 font-mono text-emerald-300">{formatCost(entry.cost_usd)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="mt-2 text-xs text-slate-500">No LLM calls recorded yet.</p>
        )}
      </div>

      <div className="card p-4">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-semibold text-slate-200">Latest benchmark</h3>
          {latest && <StatusBadge status={latest.status} />}
        </div>
        {latest ? (
          <div className="mt-3">
            <p className="text-sm text-slate-300">{latest.name}</p>
            <div className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-4">
              <div className="rounded-lg border border-slate-800 p-3">
                <div className="panel-title">Success rate</div>
                <div className="mt-1 text-xl font-semibold">{pct(latestSummary.success_rate)}</div>
              </div>
              <div className="rounded-lg border border-slate-800 p-3">
                <div className="panel-title">Passed trials</div>
                <div className="mt-1 text-xl font-semibold">
                  {latestSummary.passed ?? 0}/{latestSummary.total_trials ?? 0}
                </div>
              </div>
              <div className="rounded-lg border border-slate-800 p-3">
                <div className="panel-title">Avg iterations</div>
                <div className="mt-1 text-xl font-semibold">{latestSummary.avg_iterations ?? 0}</div>
              </div>
              <div className="rounded-lg border border-slate-800 p-3">
                <div className="panel-title">Cost / success</div>
                <div className="mt-1 font-mono text-lg font-semibold text-emerald-300">
                  {formatCost(latestSummary.cost_per_successful_task_usd)}
                </div>
              </div>
            </div>
          </div>
        ) : (
          <p className="mt-2 text-xs text-slate-500">
            No benchmark runs yet. Open the Benchmarks tab to run the repeatable evaluation suite.
          </p>
        )}
      </div>
    </div>
  );
}
