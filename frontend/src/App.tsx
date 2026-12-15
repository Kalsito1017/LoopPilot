import { useCallback, useEffect, useState } from "react";
import { api } from "./services/api";
import type { ConfigInfo, Metrics } from "./types";
import { TasksPage } from "./pages/TasksPage";
import { BenchmarksPage } from "./pages/BenchmarksPage";
import { MetricsPage } from "./pages/MetricsPage";

type View = "tasks" | "benchmarks" | "metrics";

const NAV: Array<{ id: View; label: string }> = [
  { id: "tasks", label: "Tasks" },
  { id: "benchmarks", label: "Benchmarks" },
  { id: "metrics", label: "Metrics" },
];

export default function App() {
  const [view, setView] = useState<View>("tasks");
  const [config, setConfig] = useState<ConfigInfo | null>(null);
  const [metrics, setMetrics] = useState<Metrics | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      const [cfg, met] = await Promise.all([api.getConfig(), api.getMetrics()]);
      setConfig(cfg);
      setMetrics(met);
      setLoadError(null);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  useEffect(() => {
    void refresh();
    const interval = window.setInterval(() => {
      void refresh();
    }, 4000);
    return () => window.clearInterval(interval);
  }, [refresh]);

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <header className="sticky top-0 z-30 border-b border-slate-800/80 bg-slate-950/90 backdrop-blur">
        <div className="mx-auto flex max-w-[1600px] flex-wrap items-center gap-4 px-4 py-3 md:px-6">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-gradient-to-br from-sky-500 to-indigo-600 text-sm font-bold text-white">
              LP
            </div>
            <div>
              <div className="text-sm font-semibold tracking-tight text-slate-100">LoopPilot</div>
              <div className="text-[10px] uppercase tracking-widest text-slate-500">
                autonomous browser agent
              </div>
            </div>
          </div>
          <nav className="flex items-center gap-1">
            {NAV.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => setView(item.id)}
                className={`rounded-lg px-3 py-1.5 text-sm font-medium transition-colors ${
                  view === item.id
                    ? "bg-slate-800 text-slate-100"
                    : "text-slate-400 hover:bg-slate-900 hover:text-slate-200"
                }`}
              >
                {item.label}
              </button>
            ))}
          </nav>
          <div className="ml-auto flex flex-wrap items-center gap-3 text-[11px] text-slate-400">
            {config && (
              <>
                <span className="flex items-center gap-1.5">
                  <span
                    className={`h-2 w-2 rounded-full ${
                      config.llm.configured ? "bg-emerald-400" : "bg-amber-400"
                    }`}
                  />
                  {config.llm.model}
                </span>
                <span className="hidden rounded bg-slate-900 px-2 py-0.5 font-mono text-slate-500 sm:inline">
                  {config.llm.provider} · {config.llm.structured_mode}
                </span>
                <span className="hidden text-slate-600 lg:inline">
                  allowlist: {config.safety.allowed_domains.join(", ")}
                </span>
              </>
            )}
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-[1600px] px-4 py-5 md:px-6">
        {loadError && (
          <div className="mb-4 rounded-lg border border-rose-800 bg-rose-950/40 px-3 py-2 text-xs text-rose-300">
            Backend connection error: {loadError}
          </div>
        )}
        {view === "tasks" && (
          <TasksPage config={config} onDataChanged={() => void refresh()} />
        )}
        {view === "benchmarks" && <BenchmarksPage config={config} />}
        {view === "metrics" && <MetricsPage metrics={metrics} />}
      </main>
    </div>
  );
}
