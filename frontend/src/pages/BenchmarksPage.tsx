import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../services/api";
import type {
  BenchmarkComparison,
  BenchmarkDefinition,
  BenchmarkRun,
  ConfigInfo,
} from "../types";
import { StatusBadge } from "../components/StatusBadge";

function pct(value: number | undefined): string {
  if (!value) return "0%";
  return `${(value * 100).toFixed(1)}%`;
}

function pctWithCI(value: number | undefined, ci: [number, number] | null | undefined): string {
  const base = pct(value);
  if (!ci) return base;
  return `${base} (95% CI ${Math.round(ci[0] * 100)}–${Math.round(ci[1] * 100)}%)`;
}

function formatDuration(ms: number | undefined): string {
  if (!ms) return "0s";
  const seconds = ms / 1000;
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  return `${Math.floor(seconds / 60)}m ${Math.round(seconds % 60)}s`;
}

function formatCost(value: number | undefined): string {
  if (!value) return "$0.000000";
  return `$${value.toFixed(6)}`;
}

export function BenchmarksPage({ config }: { config: ConfigInfo | null }) {
  const [definitions, setDefinitions] = useState<BenchmarkDefinition[]>([]);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [trials, setTrials] = useState(1);
  const [runs, setRuns] = useState<BenchmarkRun[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [selectedRun, setSelectedRun] = useState<BenchmarkRun | null>(null);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [compareIds, setCompareIds] = useState<Set<string>>(new Set());
  const [comparison, setComparison] = useState<BenchmarkComparison | null>(null);
  const [comparing, setComparing] = useState(false);
  const [exportingId, setExportingId] = useState<string | null>(null);

  const refreshRuns = useCallback(async () => {
    try {
      const res = await api.listBenchmarkRuns();
      setRuns(res.items);
      setSelectedRunId((current) => current || (res.items[0]?.id ?? null));
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  const refreshSelectedRun = useCallback(async (runId: string) => {
    try {
      const run = await api.getBenchmarkRun(runId);
      setSelectedRun(run);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  useEffect(() => {
    void api
      .listBenchmarks()
      .then((res) => {
        setDefinitions(res.items);
        setSelectedIds(new Set(res.items.map((b) => b.id)));
      })
      .catch((err) => setError(err instanceof Error ? err.message : String(err)));
    void refreshRuns();
  }, [refreshRuns]);

  useEffect(() => {
    if (!selectedRunId) {
      setSelectedRun(null);
      return;
    }
    void refreshSelectedRun(selectedRunId);
  }, [selectedRunId, refreshSelectedRun]);

  const hasActiveRun = useMemo(
    () => runs.some((r) => r.status === "PENDING" || r.status === "RUNNING"),
    [runs]
  );

  useEffect(() => {
    const interval = window.setInterval(() => {
      void refreshRuns();
      if (selectedRunId) void refreshSelectedRun(selectedRunId);
    }, hasActiveRun ? 2000 : 10000);
    return () => window.clearInterval(interval);
  }, [hasActiveRun, refreshRuns, refreshSelectedRun, selectedRunId]);

  const toggleId = (id: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const startRun = async () => {
    if (selectedIds.size === 0) return;
    setStarting(true);
    setError(null);
    try {
      const run = await api.startBenchmarkRun({
        benchmark_ids: definitions.filter((d) => selectedIds.has(d.id)).map((d) => d.id),
        trials,
      });
      await refreshRuns();
      setSelectedRunId(run.id);
      setSelectedRun(run);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setStarting(false);
    }
  };

  const nameById = useMemo(() => {
    const map = new Map<string, string>();
    definitions.forEach((d) => map.set(d.id, d.name));
    return map;
  }, [definitions]);

  const toggleCompare = (runId: string) => {
    setCompareIds((prev) => {
      const next = new Set(prev);
      if (next.has(runId)) next.delete(runId);
      else next.add(runId);
      return next;
    });
  };

  const loadComparison = async () => {
    if (compareIds.size < 2) return;
    setComparing(true);
    setError(null);
    try {
      const orderedIds = runs.filter((r) => compareIds.has(r.id)).map((r) => r.id);
      const data = await api.compareBenchmarkRuns(orderedIds);
      setComparison(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setComparing(false);
    }
  };

  const handleExport = async (runId: string) => {
    setExportingId(runId);
    try {
      await api.exportBenchmarkRun(runId);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setExportingId(null);
    }
  };

  const summary = selectedRun?.summary || {};
  const results = selectedRun?.results || [];

  return (
    <div className="grid gap-4 xl:grid-cols-12">
      <div className="space-y-4 xl:col-span-5">
        <div className="card p-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-200">Evaluation suite</h2>
            <div className="flex gap-2 text-[11px]">
              <button
                className="text-sky-400 hover:text-sky-300"
                onClick={() => setSelectedIds(new Set(definitions.map((d) => d.id)))}
              >
                Select all
              </button>
              <button className="text-slate-400 hover:text-slate-300" onClick={() => setSelectedIds(new Set())}>
                Clear
              </button>
            </div>
          </div>
          <div className="mt-3 max-h-[26rem] space-y-2 overflow-y-auto pr-1">
            {definitions.map((def) => (
              <label
                key={def.id}
                className={`flex cursor-pointer gap-3 rounded-lg border p-3 transition-colors ${
                  selectedIds.has(def.id)
                    ? "border-sky-700/60 bg-sky-950/20"
                    : "border-slate-800 bg-slate-950/30"
                }`}
              >
                <input
                  type="checkbox"
                  className="mt-1 h-4 w-4 accent-sky-500"
                  checked={selectedIds.has(def.id)}
                  onChange={() => toggleId(def.id)}
                />
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-[10px] text-slate-500">{def.id}</span>
                    <span className="text-sm font-medium text-slate-200">{def.name}</span>
                  </div>
                  <p className="mt-1 text-xs leading-relaxed text-slate-400">{def.description}</p>
                  <p className="mt-1.5 text-[11px] text-slate-500">{def.objective}</p>
                </div>
              </label>
            ))}
          </div>
          <div className="mt-4 grid grid-cols-2 gap-3">
            <div>
              <label className="label" htmlFor="trials">
                Trials per benchmark
              </label>
              <input
                id="trials"
                type="number"
                min={1}
                max={20}
                className="input"
                value={trials}
                onChange={(e) => setTrials(Math.max(1, Math.min(20, Number(e.target.value) || 1)))}
              />
            </div>
            <div className="flex items-end">
              <button
                className="btn-primary w-full"
                onClick={startRun}
                disabled={starting || selectedIds.size === 0}
              >
                {starting ? "Starting…" : `Run ${selectedIds.size * trials} trial${selectedIds.size * trials === 1 ? "" : "s"}`}
              </button>
            </div>
          </div>
          {config && !config.llm.configured && (
            <p className="mt-3 rounded-lg border border-amber-800/60 bg-amber-950/30 px-3 py-2 text-xs text-amber-300">
              LLM credentials are not configured. Set LLM_API_KEY in .env before running benchmarks.
            </p>
          )}
          <p className="mt-2 text-[11px] text-slate-500">
            Each trial launches a real browser task using the configured model and may incur API cost.
            Start with 1 trial per benchmark.
          </p>
          {error && (
            <div className="mt-3 rounded-lg border border-rose-800 bg-rose-950/40 px-3 py-2 text-xs text-rose-300">
              {error}
            </div>
          )}
        </div>

        <div className="card p-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-200">Benchmark runs</h2>
            {compareIds.size >= 2 && (
              <button
                type="button"
                className="btn-primary px-2 py-1 text-xs"
                onClick={loadComparison}
                disabled={comparing}
              >
                {comparing ? "Comparing…" : `Compare selected (${compareIds.size})`}
              </button>
            )}
          </div>
          <p className="mt-1 text-[11px] text-slate-500">
            Tick two or more runs to compare success rates, confidence intervals, iterations and cost.
          </p>
          <div className="mt-3 space-y-1.5">
            {runs.length === 0 && (
              <p className="py-3 text-xs text-slate-500">No runs yet.</p>
            )}
            {runs.map((run) => (
              <div
                key={run.id}
                className={`flex items-start gap-2 rounded-lg border p-3 ${
                  selectedRunId === run.id
                    ? "border-sky-700/70 bg-sky-950/20"
                    : "border-slate-800 bg-slate-950/30"
                }`}
              >
                <input
                  type="checkbox"
                  title="Select for comparison"
                  className="mt-1 h-4 w-4 accent-sky-500"
                  checked={compareIds.has(run.id)}
                  onChange={() => toggleCompare(run.id)}
                />
                <button
                  type="button"
                  onClick={() => setSelectedRunId(run.id)}
                  className="min-w-0 flex-1 text-left"
                >
                  <div className="flex items-center justify-between gap-2">
                    <StatusBadge status={run.status} />
                    <span className="text-[10px] text-slate-500">
                      {run.summary?.passed ?? 0}/{run.summary?.total_trials ?? 0} passed
                    </span>
                  </div>
                  <p className="mt-1.5 text-xs text-slate-300">{run.name}</p>
                  <p className="mt-0.5 font-mono text-[10px] text-slate-500">{run.id}</p>
                  {run.summary?.success_rate_ci95 && (
                    <p className="mt-0.5 text-[10px] text-slate-500">
                      95% CI {Math.round(run.summary.success_rate_ci95[0] * 100)}–
                      {Math.round(run.summary.success_rate_ci95[1] * 100)}%
                    </p>
                  )}
                </button>
              </div>
            ))}
          </div>
        </div>
      </div>

      <div className="space-y-4 xl:col-span-7">
        {comparison && (
          <div className="card border-sky-700/50 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-sm font-semibold text-slate-200">Run comparison</h2>
              <button
                type="button"
                className="text-xs text-slate-400 hover:text-slate-200"
                onClick={() => setComparison(null)}
              >
                Close comparison
              </button>
            </div>
            <div className="mt-3 overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="text-slate-500">
                  <tr>
                    <th className="py-1.5 pr-3 font-medium">Metric</th>
                    {comparison.runs.map((run) => (
                      <th key={run.id} className="py-1.5 pr-3 font-medium">
                        <div className="text-slate-300">{run.name}</div>
                        <div className="font-mono text-[10px] text-slate-500">{run.id}</div>
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {[
                    [
                      "Success rate (95% CI)",
                      (run: BenchmarkRun) =>
                        pctWithCI(run.summary?.success_rate, run.summary?.success_rate_ci95),
                    ],
                    [
                      "Trials (passed/total)",
                      (run: BenchmarkRun) =>
                        `${run.summary?.passed ?? 0}/${run.summary?.total_trials ?? 0}`,
                    ],
                    [
                      "Avg iterations",
                      (run: BenchmarkRun) =>
                        `${run.summary?.avg_iterations ?? 0}${run.summary?.iterations_std ? ` ± ${run.summary.iterations_std}` : ""}`,
                    ],
                    ["Avg cost", (run: BenchmarkRun) => formatCost(run.summary?.avg_cost_usd)],
                    [
                      "Cost / success",
                      (run: BenchmarkRun) =>
                        formatCost(run.summary?.cost_per_successful_task_usd),
                    ],
                    [
                      "Avg duration",
                      (run: BenchmarkRun) =>
                        `${formatDuration(run.summary?.avg_duration_ms)}${run.summary?.duration_std_ms ? ` ± ${formatDuration(run.summary.duration_std_ms)}` : ""}`,
                    ],
                    [
                      "Failure categories",
                      (run: BenchmarkRun) => {
                        const entries = Object.entries(run.summary?.failure_categories || {});
                        return entries.length
                          ? entries.map(([k, v]) => `${k}: ${v}`).join(", ")
                          : "none";
                      },
                    ],
                  ].map(([label, getter]) => (
                    <tr key={label as string} className="border-t border-slate-800/70">
                      <td className="py-1.5 pr-3 text-slate-400">{label as string}</td>
                      {comparison.runs.map((run) => (
                        <td key={run.id} className="py-1.5 pr-3 font-mono text-slate-200">
                          {(getter as (r: BenchmarkRun) => string)(run)}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <h3 className="mt-4 text-xs font-semibold text-slate-300">Per-benchmark success rates</h3>
            <div className="mt-2 overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="text-slate-500">
                  <tr>
                    <th className="py-1.5 pr-3 font-medium">Benchmark</th>
                    {comparison.runs.map((run) => (
                      <th key={run.id} className="py-1.5 pr-3 font-medium">
                        {run.id}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(comparison.benchmarks).map(([benchmarkId, bench]) => (
                    <tr key={benchmarkId} className="border-t border-slate-800/70">
                      <td className="py-1.5 pr-3 text-slate-300">
                        <span className="font-mono text-[10px] text-slate-500">{benchmarkId}</span>
                        <div>{bench.name}</div>
                      </td>
                      {comparison.runs.map((run) => {
                        const entry = bench.runs[run.id];
                        return (
                          <td key={run.id} className="py-1.5 pr-3 text-slate-200">
                            {entry
                              ? `${pctWithCI(entry.success_rate, entry.success_rate_ci95)} (${entry.passed}/${entry.trials})`
                              : "—"}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
        {!selectedRun ? (
          <div className="card flex min-h-[20rem] items-center justify-center p-8 text-sm text-slate-500">
            Run the benchmark suite to see measured success, cost, and iteration results.
          </div>
        ) : (
          <>
            <div className="card p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h2 className="text-sm font-semibold text-slate-200">{selectedRun.name}</h2>
                  <p className="font-mono text-[11px] text-slate-500">{selectedRun.id}</p>
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    className="btn-ghost px-2 py-1 text-xs"
                    onClick={() => handleExport(selectedRun.id)}
                    disabled={exportingId === selectedRun.id}
                  >
                    {exportingId === selectedRun.id ? "Exporting…" : "Export JSON"}
                  </button>
                  <StatusBadge status={selectedRun.status} />
                </div>
              </div>
              <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
                {[
                  [
                    "Success rate",
                    pctWithCI(summary.success_rate, summary.success_rate_ci95),
                  ],
                  ["Passed", `${summary.passed ?? 0}/${summary.total_trials ?? 0}`],
                  [
                    "Avg iterations",
                    `${summary.avg_iterations ?? 0}${summary.iterations_std ? ` ± ${summary.iterations_std}` : ""}`,
                  ],
                  ["Avg cost", formatCost(summary.avg_cost_usd)],
                  ["Cost / success", formatCost(summary.cost_per_successful_task_usd)],
                  ["Avg time", formatDuration(summary.avg_duration_ms)],
                ].map(([label, value]) => (
                  <div key={label} className="rounded-lg border border-slate-800 p-3">
                    <div className="panel-title">{label}</div>
                    <div className="mt-1 text-lg font-semibold text-slate-100">{value}</div>
                  </div>
                ))}
              </div>
              {summary.failure_categories && Object.keys(summary.failure_categories).length > 0 && (
                <div className="mt-3 flex flex-wrap gap-1.5 text-[11px]">
                  {Object.entries(summary.failure_categories).map(([category, count]) => (
                    <span
                      key={category}
                      className="rounded-full border border-rose-800/60 bg-rose-950/30 px-2 py-0.5 text-rose-300"
                    >
                      {category}: {String(count)}
                    </span>
                  ))}
                </div>
              )}
              {summary.model && (
                <p className="mt-3 text-xs text-slate-500">
                  Model: <span className="text-slate-300">{summary.model.model}</span> · provider{" "}
                  <span className="text-slate-300">{summary.model.provider}</span>
                </p>
              )}
              {selectedRun.status === "PENDING" || selectedRun.status === "RUNNING" ? (
                <p className="mt-3 text-xs text-sky-300">Benchmark run in progress…</p>
              ) : null}
            </div>

            <div className="card p-4">
              <h3 className="text-sm font-semibold text-slate-200">Per-benchmark results</h3>
              {summary.per_benchmark && Object.keys(summary.per_benchmark).length > 0 ? (
                <div className="mt-3 overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="text-slate-500">
                      <tr>
                        <th className="py-1.5 pr-3 font-medium">Benchmark</th>
                        <th className="py-1.5 pr-3 font-medium">Passed</th>
                        <th className="py-1.5 font-medium">Success rate</th>
                      </tr>
                    </thead>
                    <tbody>
                      {Object.entries(summary.per_benchmark).map(([id, entry]: [string, any]) => (
                        <tr key={id} className="border-t border-slate-800/70">
                          <td className="py-1.5 pr-3 text-slate-300">
                            <span className="font-mono text-[10px] text-slate-500">{id}</span>
                            <div>{nameById.get(id) || id}</div>
                          </td>
                          <td className="py-1.5 pr-3 font-mono text-slate-300">
                            {entry.passed}/{entry.trials}
                          </td>
                          <td className="py-1.5">
                            <span className={entry.success_rate === 1 ? "text-emerald-300" : entry.success_rate === 0 ? "text-rose-300" : "text-amber-300"}>
                              {pct(entry.success_rate)}
                            </span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <p className="mt-2 text-xs text-slate-500">No per-benchmark summary yet.</p>
              )}
            </div>

            <div className="card p-4">
              <h3 className="text-sm font-semibold text-slate-200">Trial results</h3>
              {results.length === 0 ? (
                <p className="mt-2 text-xs text-slate-500">No trial results yet.</p>
              ) : (
                <div className="mt-3 space-y-2">
                  {results.map((result) => (
                    <details
                      key={result.id}
                      className={`rounded-lg border p-3 ${
                        result.success ? "border-emerald-900/60 bg-emerald-950/10" : "border-rose-900/60 bg-rose-950/10"
                      }`}
                    >
                      <summary className="flex cursor-pointer flex-wrap items-center gap-2 text-xs">
                        <span className={result.success ? "text-emerald-300" : "text-rose-300"}>
                          {result.success ? "PASS" : "FAIL"}
                        </span>
                        <span className="font-mono text-[10px] text-slate-500">{result.benchmark_id}</span>
                        <span className="text-slate-300">{nameById.get(result.benchmark_id) || result.benchmark_id}</span>
                        <span className="text-slate-500">trial {result.trial}</span>
                        <span className="text-slate-500">{result.status}</span>
                        <span className="text-slate-500">{result.iterations} iter</span>
                        <span className="ml-auto font-mono text-slate-500">{formatCost(result.cost_usd)}</span>
                      </summary>
                      <div className="mt-2 space-y-1 text-xs text-slate-400">
                        {result.failure_category && (
                          <p>
                            Failure category:{" "}
                            <span className="font-mono text-rose-300">{result.failure_category}</span>
                          </p>
                        )}
                        {result.details?.reason && <p>Judge: {result.details.reason}</p>}
                        {result.error && <p className="text-rose-300/90">Error: {result.error}</p>}
                        <p>
                          Tokens: {result.total_tokens} · Recovery attempts: {result.recovery_attempts} · Duration:{" "}
                          {formatDuration(result.duration_ms)}
                        </p>
                        {result.task_id && (
                          <p className="font-mono text-[10px] text-slate-500">task: {result.task_id}</p>
                        )}
                      </div>
                    </details>
                  ))}
                </div>
              )}
            </div>
          </>
        )}
      </div>
    </div>
  );
}
