import type {
  Approval,
  BenchmarkDefinition,
  BenchmarkRun,
  ConfigInfo,
  Metrics,
  TaskDetail,
  TaskEvent,
  TaskSummary,
} from "../types";

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options?.headers || {}) },
    ...options,
  });
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      if (body?.detail) {
        message = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
      }
    } catch {
      // ignore parse failures
    }
    throw new Error(message);
  }
  return (await response.json()) as T;
}

export interface CreateTaskPayload {
  objective: string;
  start_url?: string | null;
  success_criteria?: Array<Record<string, unknown>> | null;
  config?: Record<string, number> | null;
}

export const api = {
  getConfig: () => request<ConfigInfo>("/api/config"),
  getMetrics: () => request<Metrics>("/api/metrics"),
  listTasks: (limit = 100) => request<{ items: TaskSummary[]; total: number }>(`/api/tasks?limit=${limit}`),
  createTask: (payload: CreateTaskPayload) =>
    request<TaskDetail>("/api/tasks", { method: "POST", body: JSON.stringify(payload) }),
  getTask: (taskId: string) => request<TaskDetail>(`/api/tasks/${taskId}`),
  cancelTask: (taskId: string) => request<TaskDetail>(`/api/tasks/${taskId}/cancel`, { method: "POST" }),
  getTaskEvents: (taskId: string, afterSeq = 0) =>
    request<{ items: TaskEvent[] }>(`/api/tasks/${taskId}/events?after_seq=${afterSeq}`),
  resolveApproval: (approvalId: string, decision: "approve" | "reject", note?: string) =>
    request<{ approval: Approval; task: TaskDetail }>(`/api/approvals/${approvalId}/resolve`, {
      method: "POST",
      body: JSON.stringify({ decision, note: note || null }),
    }),
  listBenchmarks: () => request<{ items: BenchmarkDefinition[] }>("/api/benchmarks"),
  listBenchmarkRuns: () => request<{ items: BenchmarkRun[] }>("/api/benchmarks/runs"),
  getBenchmarkRun: (runId: string) => request<BenchmarkRun>(`/api/benchmarks/runs/${runId}`),
  startBenchmarkRun: (payload: { benchmark_ids?: string[]; trials?: number }) =>
    request<BenchmarkRun>("/api/benchmarks/run", { method: "POST", body: JSON.stringify(payload) }),
};

export const EVENT_TYPES = [
  "task_created",
  "status",
  "observation",
  "plan",
  "decision",
  "action",
  "verification",
  "failure",
  "recovery",
  "approval_requested",
  "approval_resolved",
  "human_requested",
  "budget",
  "final",
  "log",
];

export function subscribeToTaskEvents(
  taskId: string,
  afterSeq: number,
  onEvent: (event: TaskEvent) => void,
  onError?: () => void
): () => void {
  const source = new EventSource(`/api/tasks/${taskId}/events/stream?after_seq=${afterSeq}`);
  const handler = (raw: MessageEvent) => {
    try {
      const payload = JSON.parse(raw.data) as TaskEvent;
      onEvent(payload);
    } catch {
      // ignore malformed event
    }
  };
  for (const type of EVENT_TYPES) {
    source.addEventListener(type, handler as EventListener);
  }
  source.onerror = () => {
    if (onError) onError();
  };
  return () => source.close();
}

export function artifactUrl(taskId: string, screenshotPath: string): string {
  return `/api/tasks/${taskId}/artifacts/${screenshotPath}`;
}
