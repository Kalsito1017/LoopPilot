export type TaskStatus =
  | "CREATED"
  | "PLANNING"
  | "RUNNING"
  | "VERIFYING"
  | "COMPLETED"
  | "FAILED"
  | "NEEDS_HUMAN"
  | "CANCELLED";

export interface TaskSummary {
  id: string;
  objective: string;
  status: TaskStatus;
  start_url: string | null;
  error: string | null;
  failure_category: string | null;
  iterations: number;
  browser_actions: number;
  recovery_attempts: number;
  cost_usd: number;
  total_tokens: number;
  model_name: string | null;
  created_at: string | null;
  updated_at: string | null;
  completed_at: string | null;
}

export interface TaskMetrics {
  task_id: string;
  status: string;
  iterations: number;
  browser_actions: number;
  successful_actions: number;
  failed_actions: number;
  recovery_attempts: number;
  verification_checks: number;
  verification_passed: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  llm_calls: number;
  cost_usd: number;
  duration_ms: number;
  first_attempt_success: boolean;
}

export interface Approval {
  id: string;
  task_id: string;
  kind: "action" | "plan" | string;
  action: {
    reasoning?: string;
    action?: Record<string, unknown>;
    expected_outcome?: Record<string, unknown> | null;
    plan?: {
      steps?: Array<{ index: number; description: string }>;
      revision?: number;
    };
    criteria?: Array<Record<string, unknown>>;
    analysis?: string;
    error?: string;
  };
  reason: string;
  status: "PENDING" | "APPROVED" | "REJECTED";
  resolution_note: string | null;
  created_at: string | null;
  resolved_at: string | null;
}

export interface HumanInputRequest {
  id: string;
  task_id: string;
  reason: string;
  context: Record<string, any>;
  status: "PENDING" | "RESOLVED" | "CANCELLED";
  guidance: string | null;
  created_at: string | null;
  resolved_at: string | null;
}

export interface TaskDetail extends TaskSummary {
  config: Record<string, unknown>;
  success_criteria: Array<Record<string, unknown>>;
  plan: {
    steps?: Array<{ index: number; description: string }>;
    revision?: number;
  };
  state: Record<string, any>;
  result: {
    summary?: string;
    extracted?: Record<string, any>;
    saved_results?: Array<Record<string, any>>;
    browser?: { url?: string; title?: string };
  } | null;
  created_at: string | null;
  started_at: string | null;
  metrics: TaskMetrics;
  approvals: Approval[];
  pending_approval: Approval | null;
  human_requests: HumanInputRequest[];
  pending_human_request: HumanInputRequest | null;
  usage: {
    prompt_tokens?: number;
    completion_tokens?: number;
    total_tokens?: number;
    cost_usd?: number;
    llm_calls?: number;
  };
}

export interface TaskEvent {
  id: number;
  task_id: string;
  seq: number;
  type: string;
  iteration: number | null;
  message: string | null;
  data: Record<string, any>;
  created_at: string | null;
}

export interface HealthInfo {
  status: string;
  app: string;
  environment: string;
  database: string;
  provider: string | null;
  model: string;
  llm_configured: boolean;
  worker_enabled: boolean;
  auth_required: boolean;
}

export interface ConfigInfo {
  app_name: string;
  environment: string;
  llm: {
    provider: string;
    base_url: string;
    model: string;
    structured_mode: string;
    configured: boolean;
    input_cost_per_mtok: number;
    output_cost_per_mtok: number;
    escalation_model: string | null;
    escalation_enabled: boolean;
    escalation_input_cost_per_mtok: number;
    escalation_output_cost_per_mtok: number;
  };
  budgets: Record<string, number>;
  safety: {
    allowed_domains: string[];
    sensitive_patterns: string[];
    approval_required_enabled: boolean;
  };
  fixture_base_url: string;
  worker_enabled: boolean;
  browser: { headless: boolean; screenshots_enabled: boolean };
}

export interface Metrics {
  total_tasks: number;
  status_counts: Record<string, number>;
  completed: number;
  failed: number;
  needs_human: number;
  cancelled: number;
  success_rate: number;
  first_attempt_success_rate: number;
  recovery_rate: number;
  recovery_attempts_total: number;
  recovered_tasks: number;
  human_intervention_rate: number;
  verification_accuracy: number;
  verification_checks: number;
  verification_passed: number;
  avg_iterations: number;
  avg_cost_usd: number;
  cost_per_successful_task_usd: number;
  avg_completion_time_ms: number;
  total_cost_usd: number;
  total_tokens: number;
  total_prompt_tokens: number;
  total_completion_tokens: number;
  total_browser_actions: number;
  total_llm_calls: number;
  model_usage?: Array<{
    provider: string;
    model: string;
    calls: number;
    error_calls: number;
    prompt_tokens: number;
    completion_tokens: number;
    total_tokens: number;
    cost_usd: number;
  }>;
  latest_benchmark: {
    id: string;
    name: string;
    status: string;
    summary: Record<string, any>;
    created_at: string | null;
  } | null;
}

export interface BenchmarkDefinition {
  id: string;
  name: string;
  description: string;
  objective: string;
  start_path: string;
  start_url: string;
  success_criteria: Array<Record<string, unknown>>;
  budget_overrides: Record<string, number>;
  expected: Record<string, any>;
}

export interface BenchmarkResult {
  id: number;
  benchmark_id: string;
  trial: number;
  task_id: string | null;
  success: boolean;
  status: string | null;
  failure_category: string | null;
  iterations: number;
  duration_ms: number;
  cost_usd: number;
  total_tokens: number;
  recovery_attempts: number;
  details: Record<string, any>;
  error: string | null;
}

export interface BenchmarkRun {
  id: string;
  name: string;
  status: string;
  config: Record<string, any>;
  summary: Record<string, any>;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  results?: BenchmarkResult[];
}

export interface BenchmarkComparison {
  run_ids: string[];
  runs: BenchmarkRun[];
  benchmarks: Record<
    string,
    {
      name: string;
      runs: Record<
        string,
        {
          trials: number;
          passed: number;
          success_rate: number;
          success_rate_ci95?: [number, number] | null;
          avg_iterations?: number;
          avg_cost_usd?: number;
          avg_duration_ms?: number;
          failure_categories?: Record<string, number>;
        }
      >;
    }
  >;
}
