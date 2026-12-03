export const API = process.env.NEXT_PUBLIC_API ?? "http://127.0.0.1:8000";

export async function get<T = any>(path: string): Promise<T> {
  const r = await fetch(`${API}${path}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
  return r.json();
}

export async function post<T = any>(path: string, body: unknown = {}): Promise<T> {
  const r = await fetch(`${API}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) {
    let msg = await r.text();
    try {
      msg = JSON.parse(msg).detail ?? msg;
    } catch {}
    throw new Error(msg);
  }
  return r.json();
}

export type AuditEntry = {
  id: number;
  ts: number;
  sim_date: string;
  job_id: string | null;
  task_id: string | null;
  actor: string;
  kind: string;
  message: string;
  details: any;
};

export type Task = {
  id: string;
  seq: number;
  title: string;
  description: string;
  tools: string[];
  deps: string[];
  status: string;
  output: any;
  error: string | null;
  attempts: number;
  origin: string;
};

export type Approval = {
  id: string;
  job_id: string;
  task_id: string | null;
  kind: "action" | "decision";
  tool: string | null;
  idem_key: string;
  payload: any;
  reason: string;
  evidence: any[];
  status: string;
  decision_note: string | null;
  result: any;
  created_sim: string;
};

export type JobSummary = {
  id: string;
  title: string;
  instruction: string;
  status: string;
  created_sim: string;
  progress: { total: number; done: number; waiting: number };
  pending_approvals: number;
};

export type JobView = JobSummary & {
  goal: any;
  report_md: string | null;
  replans: number;
  tasks: Task[];
  approvals: Approval[];
  waits: any[];
  conflicts: any[];
  specialist_calls: any[];
  actions: any[];
  busy: boolean;
};

export const shortTask = (id: string | null | undefined) => (id ? id.split(":").pop() : "");

export function timeOf(ts: number) {
  return new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}
