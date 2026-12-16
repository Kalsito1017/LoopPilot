import type { TaskStatus } from "../types";

const STYLES: Record<string, string> = {
  COMPLETED: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  FAILED: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  NEEDS_HUMAN: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  CANCELLED: "bg-slate-500/15 text-slate-400 border-slate-500/30",
  RUNNING: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  PLANNING: "bg-violet-500/15 text-violet-300 border-violet-500/30",
  VERIFYING: "bg-cyan-500/15 text-cyan-300 border-cyan-500/30",
  CREATED: "bg-slate-500/15 text-slate-300 border-slate-500/30",
  PENDING: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  APPROVED: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  REJECTED: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  RESOLVED: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
};

export function StatusBadge({ status }: { status: TaskStatus | string }) {
  const style = STYLES[status] || STYLES.CREATED;
  return (
    <span className={`inline-flex items-center rounded-full border px-2 py-0.5 text-[11px] font-semibold tracking-wide ${style}`}>
      {status.replace(/_/g, " ")}
    </span>
  );
}

export function eventColor(type: string): string {
  switch (type) {
    case "final":
      return "text-emerald-300";
    case "failure":
    case "budget":
      return "text-rose-300";
    case "recovery":
      return "text-amber-300";
    case "approval_requested":
    case "human_requested":
      return "text-orange-300";
    case "approval_resolved":
    case "human_input_resolved":
      return "text-emerald-300";
    case "checkpoint":
      return "text-amber-300";
    case "plan":
      return "text-violet-300";
    case "decision":
      return "text-sky-300";
    case "action":
      return "text-cyan-300";
    case "verification":
      return "text-teal-300";
    case "observation":
      return "text-slate-400";
    default:
      return "text-slate-300";
  }
}
