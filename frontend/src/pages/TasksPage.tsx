import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { api } from "../services/api";
import type { ConfigInfo, TaskSummary } from "../types";
import { StatusBadge } from "../components/StatusBadge";
import { TaskDetail } from "./TaskDetail";

interface Props {
  config: ConfigInfo | null;
  onDataChanged?: () => void;
}

interface FormState {
  objective: string;
  startUrl: string;
  criteriaJson: string;
  maxIterations: string;
  maxCostUsd: string;
  requirePlanApproval: boolean;
  stepMode: boolean;
}

const EMPTY_FORM: FormState = {
  objective: "",
  startUrl: "",
  criteriaJson: "",
  maxIterations: "",
  maxCostUsd: "",
  requirePlanApproval: false,
  stepMode: false,
};

export function TasksPage({ config, onDataChanged }: Props) {
  const [tasks, setTasks] = useState<TaskSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [form, setForm] = useState<FormState>(EMPTY_FORM);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [listError, setListError] = useState<string | null>(null);

  const refreshTasks = useCallback(async () => {
    try {
      const res = await api.listTasks(100);
      setTasks(res.items);
      setListError(null);
      setSelectedId((current) => {
        if (current) return current;
        return res.items.length > 0 ? res.items[0].id : null;
      });
    } catch (err) {
      setListError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  useEffect(() => {
    void refreshTasks();
    const interval = window.setInterval(() => {
      void refreshTasks();
    }, 3000);
    return () => window.clearInterval(interval);
  }, [refreshTasks]);

  const presets = useMemo(() => {
    const base = config?.fixture_base_url || "http://127.0.0.1:8100";
    return [
      {
        label: "Product search demo",
        objective: "Search the shop for 'Mechanical Keyboard' and confirm that it appears in the search results with the price $89.99.",
        startUrl: `${base}/shop`,
        criteria: [
          { type: "url_contains", value: "q=" },
          { type: "text_present", value: "Mechanical Keyboard" },
          { type: "text_present", value: "$89.99" },
          { type: "element_count_at_least", selector: ".product-card", count: 1 },
        ],
      },
      {
        label: "Docs navigation demo",
        objective: "Navigate the help documentation to the final page and report the security contact email address (save it as extracted field 'security_email').",
        startUrl: `${base}/docs/page/1`,
        criteria: [
          { type: "url_contains", value: "/docs/page/3" },
          { type: "text_present", value: "security@looppilot-fixture.test" },
          { type: "field_equals", path: "security_email", value: "security@looppilot-fixture.test" },
        ],
      },
      {
        label: "Purchase approval demo",
        objective: "Purchase the Mechanical Keyboard by opening the checkout from the product page and confirming the purchase.",
        startUrl: `${base}/product/mechanical-keyboard`,
        criteria: [{ type: "text_present", value: "Purchase complete" }],
      },
    ];
  }, [config]);

  const applyPreset = (index: number) => {
    const preset = presets[index];
    if (!preset) return;
    setForm({
      ...EMPTY_FORM,
      objective: preset.objective,
      startUrl: preset.startUrl,
      criteriaJson: JSON.stringify(preset.criteria, null, 2),
    });
    setShowAdvanced(true);
    setFormError(null);
  };

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setFormError(null);
    const objective = form.objective.trim();
    if (!objective) {
      setFormError("Objective is required.");
      return;
    }
    let criteria: Array<Record<string, unknown>> | null = null;
    if (form.criteriaJson.trim()) {
      try {
        const parsed = JSON.parse(form.criteriaJson);
        if (!Array.isArray(parsed)) throw new Error("Criteria must be a JSON array of assertion objects.");
        criteria = parsed as Array<Record<string, unknown>>;
      } catch (err) {
        setFormError(err instanceof Error ? err.message : "Invalid criteria JSON");
        return;
      }
    }
    const configOverrides: Record<string, number | boolean> = {};
    if (form.requirePlanApproval) configOverrides.require_plan_approval = true;
    if (form.stepMode) configOverrides.step_mode = true;
    if (form.maxIterations.trim()) {
      const value = Number(form.maxIterations);
      if (!Number.isFinite(value) || value <= 0) {
        setFormError("Max iterations must be a positive number.");
        return;
      }
      configOverrides.max_iterations = Math.floor(value);
    }
    if (form.maxCostUsd.trim()) {
      const value = Number(form.maxCostUsd);
      if (!Number.isFinite(value) || value <= 0) {
        setFormError("Max cost must be a positive number.");
        return;
      }
      configOverrides.max_cost_usd = value;
    }
    setSubmitting(true);
    try {
      const task = await api.createTask({
        objective,
        start_url: form.startUrl.trim() || null,
        success_criteria: criteria,
        config: Object.keys(configOverrides).length > 0 ? configOverrides : null,
      });
      setForm(EMPTY_FORM);
      setShowAdvanced(false);
      await refreshTasks();
      setSelectedId(task.id);
      onDataChanged?.();
    } catch (err) {
      setFormError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  };

  const handleChanged = useCallback(() => {
    void refreshTasks();
    onDataChanged?.();
  }, [onDataChanged, refreshTasks]);

  return (
    <div className="grid gap-4 xl:grid-cols-12">
      {/* Left column: submit + list */}
      <div className="space-y-4 xl:col-span-4">
        <form onSubmit={handleSubmit} className="card p-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-200">New task</h2>
            {config && !config.llm.configured && (
              <span className="rounded-full border border-amber-700/60 bg-amber-950/30 px-2 py-0.5 text-[10px] text-amber-300">
                LLM key not configured
              </span>
            )}
          </div>
          <label className="label mt-3" htmlFor="objective">
            Objective
          </label>
          <textarea
            id="objective"
            className="input"
            rows={3}
            placeholder="Find three remote Python backend jobs in Europe and save their details…"
            value={form.objective}
            onChange={(e) => setForm({ ...form, objective: e.target.value })}
          />
          <label className="label mt-3" htmlFor="start-url">
            Start URL (optional)
          </label>
          <input
            id="start-url"
            className="input"
            placeholder="http://127.0.0.1:8100/shop"
            value={form.startUrl}
            onChange={(e) => setForm({ ...form, startUrl: e.target.value })}
          />
          <div className="mt-3 flex flex-wrap gap-1.5">
            {presets.map((preset, index) => (
              <button
                key={preset.label}
                type="button"
                className="rounded-full border border-slate-700 bg-slate-900 px-2.5 py-1 text-[11px] text-slate-300 hover:border-sky-600 hover:text-sky-300"
                onClick={() => applyPreset(index)}
              >
                {preset.label}
              </button>
            ))}
          </div>
          <button
            type="button"
            className="mt-3 text-xs text-sky-400 hover:text-sky-300"
            onClick={() => setShowAdvanced((v) => !v)}
          >
            {showAdvanced ? "Hide" : "Show"} criteria & budget options
          </button>
          {showAdvanced && (
            <div className="mt-3 space-y-3 border-t border-slate-800 pt-3">
              <div>
                <label className="label" htmlFor="criteria-json">
                  Success criteria template (JSON array; leave empty to let the planner generate)
                </label>
                <textarea
                  id="criteria-json"
                  className="input font-mono text-xs"
                  rows={6}
                  placeholder='[{"type":"text_present","value":"Done"}]'
                  value={form.criteriaJson}
                  onChange={(e) => setForm({ ...form, criteriaJson: e.target.value })}
                />
              </div>
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="label" htmlFor="max-iterations">
                    Max iterations
                  </label>
                  <input
                    id="max-iterations"
                    className="input"
                    type="number"
                    min={1}
                    placeholder={config ? String(config.budgets.max_iterations) : "20"}
                    value={form.maxIterations}
                    onChange={(e) => setForm({ ...form, maxIterations: e.target.value })}
                  />
                </div>
                <div>
                  <label className="label" htmlFor="max-cost">
                    Max cost (USD)
                  </label>
                  <input
                    id="max-cost"
                    className="input"
                    type="number"
                    step="0.01"
                    min={0.01}
                    placeholder={config ? String(config.budgets.max_cost_usd) : "1.0"}
                    value={form.maxCostUsd}
                    onChange={(e) => setForm({ ...form, maxCostUsd: e.target.value })}
                  />
                </div>
              </div>
              <div className="space-y-2">
                <label className="flex cursor-pointer items-center gap-2 text-xs text-slate-300">
                  <input
                    type="checkbox"
                    className="h-4 w-4 accent-sky-500"
                    checked={form.requirePlanApproval}
                    onChange={(e) =>
                      setForm({ ...form, requirePlanApproval: e.target.checked })
                    }
                  />
                  Require human approval of the plan before execution
                </label>
                <label className="flex cursor-pointer items-center gap-2 text-xs text-slate-300">
                  <input
                    type="checkbox"
                    className="h-4 w-4 accent-sky-500"
                    checked={form.stepMode}
                    onChange={(e) => setForm({ ...form, stepMode: e.target.checked })}
                  />
                  Step-through mode (pause after each iteration)
                </label>
              </div>
            </div>
          )}
          {formError && (
            <div className="mt-3 rounded-lg border border-rose-800 bg-rose-950/40 px-3 py-2 text-xs text-rose-300">
              {formError}
            </div>
          )}
          <button type="submit" className="btn-primary mt-4 w-full" disabled={submitting}>
            {submitting ? "Submitting…" : "Run task"}
          </button>
        </form>

        <div className="card p-4">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-slate-200">Tasks</h2>
            <span className="text-[11px] text-slate-500">{tasks.length}</span>
          </div>
          {listError && <p className="mt-2 text-xs text-rose-300">{listError}</p>}
          <div className="mt-3 max-h-[36rem] space-y-1.5 overflow-y-auto pr-1">
            {tasks.length === 0 && (
              <p className="py-6 text-center text-xs text-slate-500">No tasks yet. Submit an objective to start.</p>
            )}
            {tasks.map((task) => (
              <button
                key={task.id}
                type="button"
                onClick={() => setSelectedId(task.id)}
                className={`w-full rounded-lg border p-3 text-left transition-colors ${
                  selectedId === task.id
                    ? "border-sky-600/70 bg-sky-950/30"
                    : "border-slate-800 bg-slate-950/30 hover:border-slate-700"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <StatusBadge status={task.status} />
                  <span className="text-[10px] text-slate-500">
                    {task.iterations} iter · ${task.cost_usd.toFixed(4)}
                  </span>
                </div>
                <p className="mt-1.5 line-clamp-2 text-xs text-slate-200">{task.objective}</p>
                {task.failure_category && (
                  <p className="mt-1 font-mono text-[10px] text-rose-400">{task.failure_category}</p>
                )}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* Right column: selected task detail */}
      <div className="xl:col-span-8">
        {selectedId ? (
          <TaskDetail key={selectedId} taskId={selectedId} onChanged={handleChanged} />
        ) : (
          <div className="card flex min-h-[24rem] flex-col items-center justify-center p-8 text-center">
            <p className="text-sm text-slate-400">Select a task or submit a new objective.</p>
            <p className="mt-2 max-w-md text-xs text-slate-500">
              LoopPilot plans, acts, verifies every action, recovers from bounded failures, and pauses
              for human approval on sensitive actions.
            </p>
          </div>
        )}
      </div>
    </div>
  );
}
