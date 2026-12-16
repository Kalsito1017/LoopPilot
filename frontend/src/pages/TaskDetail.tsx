import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { artifactUrl, api, subscribeToTaskEvents } from "../services/api";
import type { TaskDetail as TaskDetailType, TaskEvent } from "../types";
import { JsonBlock } from "../components/JsonBlock";
import { StatusBadge, eventColor } from "../components/StatusBadge";

const ACTIVE_STATUSES = new Set(["CREATED", "PLANNING", "RUNNING", "VERIFYING"]);

function formatMs(ms: number): string {
  if (!ms) return "0s";
  if (ms < 1000) return `${ms}ms`;
  const seconds = ms / 1000;
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  return `${Math.floor(seconds / 60)}m ${Math.round(seconds % 60)}s`;
}

function formatCost(cost: number): string {
  if (!cost) return "$0.000000";
  return `$${cost.toFixed(6)}`;
}

function timeLabel(iso: string | null | undefined): string {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleTimeString();
  } catch {
    return "";
  }
}

interface BrowserInfo {
  url: string;
  title: string;
  screenshot_path: string | null;
  text_excerpt: string;
  elements: Array<{ ref: string; role: string; name: string; value?: string }>;
}

function extractBrowserInfo(task: TaskDetailType | null, events: TaskEvent[]): BrowserInfo {
  const fallback: BrowserInfo = {
    url: task?.state?.browser?.url || "",
    title: task?.state?.browser?.title || "",
    screenshot_path: null,
    text_excerpt: "",
    elements: [],
  };
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const event = events[i];
    const data = event.data || {};
    if (event.type === "observation") {
      return {
        url: data.url || fallback.url,
        title: data.title || fallback.title,
        screenshot_path: data.screenshot_path || null,
        text_excerpt: data.text_excerpt || "",
        elements: Array.isArray(data.elements) ? data.elements : [],
      };
    }
    if (event.type === "verification" && data.post_observation) {
      const post = data.post_observation;
      return {
        url: post.url || fallback.url,
        title: post.title || fallback.title,
        screenshot_path: post.screenshot_path || null,
        text_excerpt: post.text_excerpt || "",
        elements: [],
      };
    }
  }
  return fallback;
}

export function TaskDetail({ taskId, onChanged }: { taskId: string; onChanged?: () => void }) {
  const [task, setTask] = useState<TaskDetailType | null>(null);
  const [events, setEvents] = useState<TaskEvent[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [approvalNote, setApprovalNote] = useState("");
  const [resolving, setResolving] = useState(false);
  const [humanGuidance, setHumanGuidance] = useState("");
  const [resumingHuman, setResumingHuman] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [editedPlanText, setEditedPlanText] = useState("");
  const [editedCriteriaText, setEditedCriteriaText] = useState("");
  const [editedActionText, setEditedActionText] = useState("");
  const [pausing, setPausing] = useState(false);
  const [resuming, setResuming] = useState(false);
  const refreshTimer = useRef<number | null>(null);
  const taskIdRef = useRef(taskId);
  taskIdRef.current = taskId;

  const refreshTask = useCallback(async (id: string) => {
    try {
      const detail = await api.getTask(id);
      if (taskIdRef.current === id) {
        setTask(detail);
        setError(null);
      }
    } catch (err) {
      if (taskIdRef.current === id) {
        setError(err instanceof Error ? err.message : String(err));
      }
    }
  }, []);

  const scheduleRefresh = useCallback(
    (id: string) => {
      if (refreshTimer.current !== null) window.clearTimeout(refreshTimer.current);
      refreshTimer.current = window.setTimeout(() => {
        refreshTimer.current = null;
        void refreshTask(id);
        onChanged?.();
      }, 250);
    },
    [onChanged, refreshTask]
  );

  useEffect(() => {
    let cancelled = false;
    let unsubscribe: (() => void) | null = null;
    setLoading(true);
    setTask(null);
    setEvents([]);
    setError(null);
    setApprovalNote("");
    setHumanGuidance("");

    const load = async () => {
      try {
        const [detail, history] = await Promise.all([
          api.getTask(taskId),
          api.getTaskEvents(taskId, 0),
        ]);
        if (cancelled) return;
        setTask(detail);
        const initialEvents = history.items;
        setEvents(initialEvents);
        const lastSeq = initialEvents.reduce((max, ev) => Math.max(max, ev.seq), 0);
        unsubscribe = subscribeToTaskEvents(
          taskId,
          lastSeq,
          (incoming) => {
            if (cancelled) return;
            setEvents((prev) => {
              if (prev.some((ev) => ev.seq === incoming.seq)) return prev;
              return [...prev, incoming].sort((a, b) => a.seq - b.seq);
            });
            scheduleRefresh(taskId);
            if (incoming.type === "final" || incoming.type === "status") {
              void refreshTask(taskId);
            }
          },
          () => {
            // Polling fallback handles transient SSE disconnects
          }
        );
        setLoading(false);
      } catch (err) {
        if (cancelled) return;
        setError(err instanceof Error ? err.message : String(err));
        setLoading(false);
      }
    };
    void load();

    return () => {
      cancelled = true;
      if (unsubscribe) unsubscribe();
      if (refreshTimer.current !== null) window.clearTimeout(refreshTimer.current);
    };
  }, [taskId, refreshTask, scheduleRefresh]);

  // Polling fallback / synchronization while task is active
  useEffect(() => {
    if (!task) return;
    if (!ACTIVE_STATUSES.has(task.status)) return;
    const interval = window.setInterval(() => {
      void refreshTask(task.id);
      void api
        .getTaskEvents(task.id, 0)
        .then((res) => {
          setEvents((prev) => {
            const seen = new Set(prev.map((e) => e.seq));
            const merged = [...prev, ...res.items.filter((e) => !seen.has(e.seq))];
            merged.sort((a, b) => a.seq - b.seq);
            return merged;
          });
        })
        .catch(() => undefined);
    }, 3000);
    return () => window.clearInterval(interval);
  }, [task?.id, task?.status, refreshTask]);

  const browserInfo = useMemo(() => extractBrowserInfo(task, events), [task, events]);
  const reversedEvents = useMemo(() => [...events].reverse(), [events]);
  const pendingApproval = task?.pending_approval || task?.approvals.find((a) => a.status === "PENDING") || null;
  const pendingHuman =
    task?.pending_human_request ||
    task?.human_requests?.find((r) => r.status === "PENDING") ||
    null;

  useEffect(() => {
    if (!pendingApproval) {
      setEditedPlanText("");
      setEditedCriteriaText("");
      setEditedActionText("");
      return;
    }
    const payload = pendingApproval.action || {};
    if (pendingApproval.kind === "plan") {
      const steps = payload.plan?.steps || [];
      setEditedPlanText(steps.map((s) => s.description).join("\n"));
      setEditedCriteriaText(JSON.stringify(payload.criteria || [], null, 2));
      setEditedActionText("");
    } else {
      setEditedPlanText("");
      setEditedCriteriaText("");
      setEditedActionText(JSON.stringify(payload.action || {}, null, 2));
    }
  }, [pendingApproval?.id]);

  const handlePause = async () => {
    if (!task) return;
    setPausing(true);
    setError(null);
    try {
      await api.pauseTask(task.id);
      await refreshTask(task.id);
      onChanged?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setPausing(false);
    }
  };

  const handleResume = async () => {
    if (!task) return;
    setResuming(true);
    setError(null);
    try {
      await api.resumeTask(task.id);
      await refreshTask(task.id);
      onChanged?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setResuming(false);
    }
  };

  const handleHumanGuidance = async (event: FormEvent) => {
    event.preventDefault();
    if (!pendingHuman) return;
    const guidance = humanGuidance.trim();
    if (!guidance) {
      setError("Please provide guidance before resuming the task.");
      return;
    }
    setResumingHuman(true);
    setError(null);
    try {
      await api.resolveHumanRequest(pendingHuman.id, guidance);
      setHumanGuidance("");
      await refreshTask(taskId);
      onChanged?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setResumingHuman(false);
    }
  };

  const handleApproval = async (decision: "approve" | "reject") => {
    if (!pendingApproval) return;
    setError(null);
    const edits: {
      edited_plan?: string[] | null;
      edited_criteria?: Array<Record<string, unknown>> | null;
      edited_action?: Record<string, unknown> | null;
    } = {};
    if (decision === "approve") {
      if (pendingApproval.kind === "plan") {
        const lines = editedPlanText
          .split("\n")
          .map((line) => line.trim())
          .filter(Boolean);
        if (lines.length === 0) {
          setError("Plan must contain at least one step.");
          return;
        }
        let parsedCriteria: unknown;
        try {
          parsedCriteria = JSON.parse(editedCriteriaText || "[]");
        } catch {
          setError("Edited success criteria must be valid JSON.");
          return;
        }
        if (!Array.isArray(parsedCriteria)) {
          setError("Edited success criteria must be a JSON array.");
          return;
        }
        edits.edited_plan = lines;
        edits.edited_criteria = parsedCriteria as Array<Record<string, unknown>>;
      } else {
        const original = JSON.stringify(pendingApproval.action?.action || {}, null, 2);
        if (editedActionText.trim() && editedActionText.trim() !== original.trim()) {
          try {
            const parsed = JSON.parse(editedActionText);
            if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
              setError("Edited action must be a JSON object.");
              return;
            }
            edits.edited_action = parsed as Record<string, unknown>;
          } catch {
            setError("Edited action must be valid JSON.");
            return;
          }
        }
      }
    }
    setResolving(true);
    try {
      await api.resolveApproval(
        pendingApproval.id,
        decision,
        approvalNote || undefined,
        decision === "approve" ? edits : undefined
      );
      setApprovalNote("");
      await refreshTask(taskId);
      onChanged?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setResolving(false);
    }
  };

  const handleCancel = async () => {
    if (!task) return;
    setCancelling(true);
    try {
      await api.cancelTask(task.id);
      await refreshTask(task.id);
      onChanged?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setCancelling(false);
    }
  };

  if (loading) {
    return (
      <div className="card p-6 text-sm text-slate-400">Loading task…</div>
    );
  }

  if (!task) {
    return (
      <div className="card border-rose-800/60 p-6 text-sm text-rose-300">
        {error || "Task not found"}
      </div>
    );
  }

  const metrics = task.metrics;
  const completedSteps = new Set<number>(task.state?.completed_steps || []);
  const planSteps: Array<{ index: number; description: string }> = task.plan?.steps || [];
  const savedResults: Array<Record<string, any>> = task.result?.saved_results || task.state?.saved_results || [];
  const extracted = task.result?.extracted || task.state?.extracted || {};
  const isActive = ACTIVE_STATUSES.has(task.status);
  const canCancel = !["COMPLETED", "FAILED", "CANCELLED"].includes(task.status);
  const manualPaused = Boolean(task.state?.manual_pause);
  const stepPaused = Boolean(task.state?.step_pause);
  const resumablePause =
    task.status === "NEEDS_HUMAN" &&
    (manualPaused || stepPaused) &&
    !pendingApproval &&
    !pendingHuman;
  const pauseRequested = Boolean(task.state?.pause_requested);

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="card p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <StatusBadge status={task.status} />
              <span className="font-mono text-xs text-slate-500">{task.id}</span>
              {task.model_name && (
                <span className="rounded bg-slate-800 px-2 py-0.5 text-[11px] text-slate-400">
                  {task.model_name}
                </span>
              )}
            </div>
            <h2 className="mt-2 text-lg font-semibold text-slate-100">{task.objective}</h2>
            {task.start_url && (
              <p className="mt-1 truncate font-mono text-xs text-slate-500">{task.start_url}</p>
            )}
          </div>
          <div className="flex items-center gap-2">
            {isActive && (
              <span className="flex items-center gap-2 text-xs text-sky-300">
                <span className="h-2 w-2 animate-pulse rounded-full bg-sky-400" />
                live
              </span>
            )}
            {isActive && (
              <button
                className="btn-ghost"
                onClick={handlePause}
                disabled={pausing || pauseRequested}
              >
                {pausing ? "Pausing…" : pauseRequested ? "Pause requested" : "Pause"}
              </button>
            )}
            {resumablePause && (
              <button className="btn-primary" onClick={handleResume} disabled={resuming}>
                {resuming ? "Resuming…" : stepPaused ? "Continue one step" : "Resume task"}
              </button>
            )}
            {canCancel && (
              <button className="btn-danger" onClick={handleCancel} disabled={cancelling}>
                {cancelling ? "Cancelling…" : "Cancel task"}
              </button>
            )}
          </div>
        </div>
        {resumablePause && (
          <div className="mt-3 rounded-lg border border-amber-800/60 bg-amber-950/20 px-3 py-2 text-xs text-amber-200">
            {stepPaused
              ? `Step-through checkpoint after iteration ${task.state?.step_pause?.iteration ?? metrics.iterations}. Click “Continue one step” to execute the next iteration.`
              : "Task is paused by the operator. Click “Resume task” to continue execution."}
          </div>
        )}
        {error && (
          <div className="mt-3 rounded-lg border border-rose-800 bg-rose-950/40 px-3 py-2 text-xs text-rose-300">
            {error}
          </div>
        )}
        {task.failure_category && (
          <div className="mt-3 rounded-lg border border-rose-800/60 bg-rose-950/30 px-3 py-2 text-xs text-rose-300">
            Failure category: <span className="font-mono">{task.failure_category}</span>
          </div>
        )}
        {task.status === "FAILED" && task.error && (
          <div className="mt-3 rounded-lg border border-rose-800/60 bg-rose-950/30 px-3 py-2 text-sm text-rose-200">
            {task.error}
          </div>
        )}
        {task.status === "NEEDS_HUMAN" && task.error && (
          <div className="mt-3 rounded-lg border border-amber-800/60 bg-amber-950/30 px-3 py-2 text-sm text-amber-200">
            {task.error}
          </div>
        )}
      </div>

      {/* Pending approval */}
      {pendingApproval && (
        <div className="card border-amber-700/60 bg-amber-950/20 p-5">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-amber-200">
              {pendingApproval.kind === "plan"
                ? "Plan approval required"
                : "Human authorization required"}
            </h3>
            <StatusBadge status={pendingApproval.status} />
          </div>
          <p className="mt-2 text-sm text-amber-100/90">{pendingApproval.reason}</p>
          {pendingApproval.kind === "plan" ? (
            <div className="mt-3 grid gap-3 lg:grid-cols-2">
              <div>
                <label className="label" htmlFor="edited-plan">
                  Plan steps (one per line — edit before approving if needed)
                </label>
                <textarea
                  id="edited-plan"
                  className="input font-mono text-xs"
                  rows={8}
                  value={editedPlanText}
                  onChange={(e) => setEditedPlanText(e.target.value)}
                />
                {pendingApproval.action?.analysis && (
                  <p className="mt-2 text-xs text-slate-400">
                    Planner analysis: {pendingApproval.action.analysis}
                  </p>
                )}
              </div>
              <div>
                <label className="label" htmlFor="edited-criteria">
                  Success criteria (JSON array — editable)
                </label>
                <textarea
                  id="edited-criteria"
                  className="input font-mono text-xs"
                  rows={8}
                  value={editedCriteriaText}
                  onChange={(e) => setEditedCriteriaText(e.target.value)}
                />
              </div>
              <div className="lg:col-span-2">
                <label className="label" htmlFor="approval-note">
                  Resolution note (optional)
                </label>
                <textarea
                  id="approval-note"
                  className="input"
                  rows={2}
                  value={approvalNote}
                  onChange={(e) => setApprovalNote(e.target.value)}
                  placeholder="Reason for approving or rejecting the plan…"
                />
                <div className="mt-2 flex gap-2">
                  <button
                    className="btn-success"
                    disabled={resolving}
                    onClick={() => handleApproval("approve")}
                  >
                    Approve plan & start
                  </button>
                  <button
                    className="btn-danger"
                    disabled={resolving}
                    onClick={() => handleApproval("reject")}
                  >
                    Reject plan
                  </button>
                </div>
              </div>
            </div>
          ) : (
            <div className="mt-3 grid gap-3 lg:grid-cols-2">
              <div>
                <div className="panel-title mb-1">Proposed action</div>
                <JsonBlock
                  value={
                    pendingApproval.action?.action
                      ? {
                          reasoning: pendingApproval.action.reasoning,
                          action: pendingApproval.action.action,
                          expected_outcome: pendingApproval.action.expected_outcome,
                        }
                      : pendingApproval.action
                  }
                />
                <label className="label mt-3" htmlFor="edited-action">
                  Edit action JSON (optional — only fill value or navigate URL changes)
                </label>
                <textarea
                  id="edited-action"
                  className="input font-mono text-xs"
                  rows={5}
                  value={editedActionText}
                  onChange={(e) => setEditedActionText(e.target.value)}
                />
                <p className="mt-1 text-[11px] text-slate-500">
                  Masked sensitive values like “***REDACTED***” must be replaced with a real value if
                  you edit them.
                </p>
              </div>
              <div className="flex flex-col justify-between gap-3">
                <div>
                  <label className="label" htmlFor="approval-note">
                    Resolution note (optional)
                  </label>
                  <textarea
                    id="approval-note"
                    className="input"
                    rows={3}
                    value={approvalNote}
                    onChange={(e) => setApprovalNote(e.target.value)}
                    placeholder="Reason for approving or rejecting…"
                  />
                </div>
                <div className="flex gap-2">
                  <button
                    className="btn-success flex-1"
                    disabled={resolving}
                    onClick={() => handleApproval("approve")}
                  >
                    Approve action
                  </button>
                  <button
                    className="btn-danger flex-1"
                    disabled={resolving}
                    onClick={() => handleApproval("reject")}
                  >
                    Reject
                  </button>
                </div>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Pending human input */}
      {pendingHuman && (
        <form onSubmit={handleHumanGuidance} className="card border-sky-700/60 bg-sky-950/20 p-5">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-sky-200">Human input requested</h3>
            <StatusBadge status={pendingHuman.status} />
          </div>
          <p className="mt-2 text-sm text-sky-50/90">{pendingHuman.reason}</p>
          {pendingHuman.context?.observation && (
            <div className="mt-3 grid gap-3 lg:grid-cols-2">
              <div>
                <div className="panel-title mb-1">Page context</div>
                <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3 text-xs text-slate-300">
                  <div className="font-mono text-[11px] text-slate-400">
                    {pendingHuman.context.observation.url || pendingHuman.context.browser?.url}
                  </div>
                  <div className="mt-1 text-slate-200">
                    {pendingHuman.context.observation.title || pendingHuman.context.browser?.title}
                  </div>
                  <pre className="mt-2 max-h-32 overflow-auto whitespace-pre-wrap font-sans text-xs text-slate-400">
                    {pendingHuman.context.observation.text_excerpt || ""}
                  </pre>
                </div>
              </div>
              <div>
                <label className="label" htmlFor="human-guidance">
                  Guidance for LoopPilot
                </label>
                <textarea
                  id="human-guidance"
                  className="input"
                  rows={4}
                  value={humanGuidance}
                  onChange={(e) => setHumanGuidance(e.target.value)}
                  placeholder="Tell LoopPilot how to proceed, e.g. what to do instead or which facts to use…"
                />
                <button type="submit" className="btn-primary mt-2 w-full" disabled={resumingHuman}>
                  {resumingHuman ? "Resuming…" : "Resume with guidance"}
                </button>
              </div>
            </div>
          )}
          {!pendingHuman.context?.observation && (
            <div className="mt-3">
              <label className="label" htmlFor="human-guidance">
                Guidance for LoopPilot
              </label>
              <textarea
                id="human-guidance"
                className="input"
                rows={3}
                value={humanGuidance}
                onChange={(e) => setHumanGuidance(e.target.value)}
                placeholder="Tell LoopPilot how to proceed…"
              />
              <button type="submit" className="btn-primary mt-2" disabled={resumingHuman}>
                {resumingHuman ? "Resuming…" : "Resume with guidance"}
              </button>
            </div>
          )}
        </form>
      )}

      {/* Metrics */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 xl:grid-cols-7">
        {[
          ["Iterations", `${metrics.iterations}`],
          ["Browser actions", `${metrics.browser_actions}`],
          ["Verified actions", `${metrics.successful_actions}`],
          ["Failed actions", `${metrics.failed_actions}`],
          ["Recovery attempts", `${metrics.recovery_attempts}`],
          ["Tokens", `${metrics.total_tokens}`],
          ["Cost", formatCost(metrics.cost_usd)],
        ].map(([label, value]) => (
          <div key={label} className="card p-3">
            <div className="panel-title">{label}</div>
            <div className="mt-1 truncate text-lg font-semibold text-slate-100">{value}</div>
          </div>
        ))}
      </div>

      {/* Result / final explanation */}
      {task.result && (
        <div className="card border-emerald-800/50 bg-emerald-950/20 p-5">
          <h3 className="text-sm font-semibold text-emerald-200">Final result</h3>
          <p className="mt-2 whitespace-pre-wrap text-sm text-emerald-50/90">
            {task.result.summary || "Completed"}
          </p>
          {Object.keys(extracted).length > 0 && (
            <div className="mt-3">
              <div className="panel-title mb-1">Extracted data</div>
              <JsonBlock value={extracted} />
            </div>
          )}
          {savedResults.length > 0 && (
            <div className="mt-3">
              <div className="panel-title mb-1">Saved results ({savedResults.length})</div>
              <JsonBlock value={savedResults} />
            </div>
          )}
        </div>
      )}

      <div className="grid gap-4 xl:grid-cols-5">
        {/* Browser state */}
        <div className="card p-4 xl:col-span-3">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-slate-200">Browser state</h3>
            <span className="truncate font-mono text-[11px] text-slate-500">{browserInfo.url}</span>
          </div>
          {browserInfo.screenshot_path ? (
            <div className="mt-3 overflow-hidden rounded-lg border border-slate-800 bg-slate-950">
              <img
                key={browserInfo.screenshot_path}
                src={artifactUrl(task.id, browserInfo.screenshot_path)}
                alt="Latest browser screenshot"
                className="h-auto w-full"
                onError={(e) => {
                  (e.currentTarget as HTMLImageElement).style.display = "none";
                }}
              />
            </div>
          ) : (
            <div className="mt-3 flex h-48 items-center justify-center rounded-lg border border-dashed border-slate-800 text-xs text-slate-500">
              No screenshot captured yet
            </div>
          )}
          {browserInfo.title && (
            <p className="mt-2 text-xs text-slate-400">Page title: {browserInfo.title}</p>
          )}
          {browserInfo.text_excerpt && (
            <div className="mt-3">
              <div className="panel-title mb-1">Visible page text</div>
              <pre className="max-h-40 overflow-auto whitespace-pre-wrap rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs text-slate-300">
                {browserInfo.text_excerpt}
              </pre>
            </div>
          )}
          {browserInfo.elements.length > 0 && (
            <details className="mt-3 rounded-lg border border-slate-800 bg-slate-950/50 p-3">
              <summary className="cursor-pointer text-xs font-medium text-slate-300">
                Interactive elements ({browserInfo.elements.length})
              </summary>
              <div className="mt-2 space-y-1">
                {browserInfo.elements.map((el) => (
                  <div key={el.ref} className="flex flex-wrap items-center gap-2 text-xs">
                    <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-sky-300">{el.ref}</span>
                    <span className="text-slate-500">{el.role}</span>
                    <span className="text-slate-200">{el.name || "(unnamed)"}</span>
                    {el.value && <span className="text-slate-500">value={JSON.stringify(el.value)}</span>}
                  </div>
                ))}
              </div>
            </details>
          )}
        </div>

        {/* Plan + criteria + state */}
        <div className="space-y-4 xl:col-span-2">
          <div className="card p-4">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold text-slate-200">Execution plan</h3>
              <span className="text-[11px] text-slate-500">revision {task.plan?.revision ?? 0}</span>
            </div>
            {planSteps.length === 0 ? (
              <p className="mt-2 text-xs text-slate-500">No plan yet</p>
            ) : (
              <ol className="mt-2 space-y-2">
                {planSteps.map((step) => (
                  <li key={step.index} className="flex items-start gap-2 text-sm">
                    <span
                      className={`mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded border text-[10px] ${
                        completedSteps.has(step.index)
                          ? "border-emerald-500 bg-emerald-500/20 text-emerald-300"
                          : "border-slate-700 text-transparent"
                      }`}
                    >
                      ✓
                    </span>
                    <span className={completedSteps.has(step.index) ? "text-slate-400 line-through" : "text-slate-200"}>
                      {step.description}
                    </span>
                  </li>
                ))}
              </ol>
            )}
          </div>
          <div className="card p-4">
            <h3 className="text-sm font-semibold text-slate-200">Success criteria</h3>
            <div className="mt-2">
              <JsonBlock value={task.success_criteria || []} />
            </div>
          </div>
          {task.approvals.length > 0 && (
            <div className="card p-4">
              <h3 className="text-sm font-semibold text-slate-200">Approval history</h3>
              <div className="mt-2 space-y-2">
                {task.approvals.map((approval) => (
                  <div key={approval.id} className="rounded-lg border border-slate-800 p-2 text-xs">
                    <div className="flex items-center justify-between gap-2">
                      <StatusBadge status={approval.status} />
                      <span className="text-slate-500">{timeLabel(approval.resolved_at || approval.created_at)}</span>
                    </div>
                    <p className="mt-1 text-slate-400">{approval.reason}</p>
                    {approval.resolution_note && (
                      <p className="mt-1 text-slate-300">Note: {approval.resolution_note}</p>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}
          {(task.human_requests?.length || 0) > 0 && (
            <div className="card p-4">
              <h3 className="text-sm font-semibold text-slate-200">Human input history</h3>
              <div className="mt-2 space-y-2">
                {(task.human_requests || []).map((request) => (
                  <div key={request.id} className="rounded-lg border border-slate-800 p-2 text-xs">
                    <div className="flex items-center justify-between gap-2">
                      <StatusBadge status={request.status} />
                      <span className="text-slate-500">{timeLabel(request.resolved_at || request.created_at)}</span>
                    </div>
                    <p className="mt-1 text-slate-400">{request.reason}</p>
                    {request.guidance && (
                      <p className="mt-1 text-slate-300">Guidance: {request.guidance}</p>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}
          {Object.keys(extracted).length > 0 && !task.result && (
            <div className="card p-4">
              <h3 className="text-sm font-semibold text-slate-200">Extracted data so far</h3>
              <div className="mt-2">
                <JsonBlock value={extracted} />
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Timeline */}
      <div className="card p-4">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-semibold text-slate-200">Execution trace</h3>
          <span className="text-[11px] text-slate-500">{events.length} events</span>
        </div>
        <div className="mt-3 max-h-[32rem] space-y-2 overflow-y-auto pr-1">
          {reversedEvents.length === 0 && (
            <p className="text-xs text-slate-500">No events recorded yet.</p>
          )}
          {reversedEvents.map((event) => (
            <details key={event.id ?? event.seq} className="rounded-lg border border-slate-800 bg-slate-950/50">
              <summary className="flex cursor-pointer flex-wrap items-center gap-2 px-3 py-2 text-xs">
                {event.iteration !== null && event.iteration !== undefined && (
                  <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
                    #{event.iteration}
                  </span>
                )}
                <span className={`font-semibold uppercase tracking-wide ${eventColor(event.type)}`}>
                  {event.type.replace(/_/g, " ")}
                </span>
                <span className="min-w-0 flex-1 truncate text-slate-300">{event.message || ""}</span>
                <span className="text-[10px] text-slate-500">{timeLabel(event.created_at)}</span>
              </summary>
              <div className="border-t border-slate-800 px-3 py-2">
                <JsonBlock value={event.data || {}} />
              </div>
            </details>
          ))}
        </div>
      </div>
    </div>
  );
}
