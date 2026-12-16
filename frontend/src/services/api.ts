import type {
  Approval,
  BenchmarkComparison,
  BenchmarkDefinition,
  BenchmarkRun,
  ConfigInfo,
  HealthInfo,
  HumanInputRequest,
  Metrics,
  TaskDetail,
  TaskEvent,
  TaskSummary,
} from "../types";

const TOKEN_KEY = "looppilot_api_token";

let apiToken = "";
try {
  apiToken = window.localStorage.getItem(TOKEN_KEY) || "";
} catch {
  apiToken = "";
}

export class ApiAuthError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ApiAuthError";
  }
}

export function getApiToken(): string {
  return apiToken;
}

export function setApiToken(token: string): void {
  apiToken = token.trim();
  try {
    if (apiToken) window.localStorage.setItem(TOKEN_KEY, apiToken);
    else window.localStorage.removeItem(TOKEN_KEY);
  } catch {
    // ignore storage failures
  }
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...((options?.headers as Record<string, string>) || {}),
  };
  if (apiToken) headers["Authorization"] = `Bearer ${apiToken}`;
  const response = await fetch(path, { ...options, headers });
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
    if (response.status === 401) throw new ApiAuthError(message);
    throw new Error(message);
  }
  return (await response.json()) as T;
}

export interface CreateTaskPayload {
  objective: string;
  start_url?: string | null;
  success_criteria?: Array<Record<string, unknown>> | null;
  config?: Record<string, number | boolean> | null;
}

export const api = {
  getHealth: () => request<HealthInfo>("/api/health"),
  getConfig: () => request<ConfigInfo>("/api/config"),
  getMetrics: () => request<Metrics>("/api/metrics"),
  listTasks: (limit = 100) => request<{ items: TaskSummary[]; total: number }>(`/api/tasks?limit=${limit}`),
  createTask: (payload: CreateTaskPayload) =>
    request<TaskDetail>("/api/tasks", { method: "POST", body: JSON.stringify(payload) }),
  getTask: (taskId: string) => request<TaskDetail>(`/api/tasks/${taskId}`),
  cancelTask: (taskId: string) => request<TaskDetail>(`/api/tasks/${taskId}/cancel`, { method: "POST" }),
  getTaskEvents: (taskId: string, afterSeq = 0) =>
    request<{ items: TaskEvent[] }>(`/api/tasks/${taskId}/events?after_seq=${afterSeq}`),
  resolveApproval: (
    approvalId: string,
    decision: "approve" | "reject",
    note?: string,
    edits?: {
      edited_plan?: string[] | null;
      edited_criteria?: Array<Record<string, unknown>> | null;
      edited_action?: Record<string, unknown> | null;
    }
  ) =>
    request<{ approval: Approval; task: TaskDetail }>(`/api/approvals/${approvalId}/resolve`, {
      method: "POST",
      body: JSON.stringify({
        decision,
        note: note || null,
        ...(edits || {}),
      }),
    }),
  pauseTask: (taskId: string) =>
    request<TaskDetail>(`/api/tasks/${taskId}/pause`, { method: "POST" }),
  resumeTask: (taskId: string) =>
    request<TaskDetail>(`/api/tasks/${taskId}/resume`, { method: "POST" }),
  resolveHumanRequest: (requestId: string, guidance: string) =>
    request<{ request: HumanInputRequest; task: TaskDetail }>(
      `/api/human-requests/${requestId}/resolve`,
      {
        method: "POST",
        body: JSON.stringify({ guidance }),
      }
    ),
  listBenchmarks: () => request<{ items: BenchmarkDefinition[] }>("/api/benchmarks"),
  listBenchmarkRuns: () => request<{ items: BenchmarkRun[] }>("/api/benchmarks/runs"),
  getBenchmarkRun: (runId: string) => request<BenchmarkRun>(`/api/benchmarks/runs/${runId}`),
  startBenchmarkRun: (payload: {
    benchmark_ids?: string[];
    trials?: number;
    budget_overrides?: Record<string, number>;
  }) =>
    request<BenchmarkRun>("/api/benchmarks/run", { method: "POST", body: JSON.stringify(payload) }),
  compareBenchmarkRuns: (runIds: string[]) =>
    request<BenchmarkComparison>(
      `/api/benchmarks/compare?run_ids=${encodeURIComponent(runIds.join(","))}`
    ),
  exportBenchmarkRun: async (runId: string): Promise<void> => {
    const headers: Record<string, string> = {};
    if (apiToken) headers["Authorization"] = `Bearer ${apiToken}`;
    const response = await fetch(`/api/benchmarks/runs/${runId}/export`, { headers });
    if (!response.ok) {
      if (response.status === 401) throw new ApiAuthError("Invalid or missing API token");
      throw new Error(`${response.status} ${response.statusText}`);
    }
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `looppilot-benchmark-${runId}.json`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  },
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
  "human_input_resolved",
  "checkpoint",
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
  const tokenQuery = apiToken ? `&api_key=${encodeURIComponent(apiToken)}` : "";
  const source = new EventSource(
    `/api/tasks/${taskId}/events/stream?after_seq=${afterSeq}${tokenQuery}`
  );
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
