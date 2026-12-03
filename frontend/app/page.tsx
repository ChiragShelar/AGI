"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { API, Approval, AuditEntry, JobSummary, JobView, get, post } from "@/lib/api";
import JobPanel from "@/components/JobPanel";
import Approvals from "@/components/Approvals";
import Timeline from "@/components/Timeline";
import World from "@/components/World";
import { Catalogue, ProjectContext } from "@/components/Context";

const EXAMPLES = [
  "Chase every submittal more than a week late, update the submittal log as vendors reply, and tell me which ones put the schedule at risk.",
  "Get the 480V switchgear package for Project Alpha ordered by 2027-03-15 within a budget of $500,000.",
  "Investigate why the underground electrical work (ELEC-200) is delayed and prepare a recovery plan.",
  "Prepare this week's progress report for the owner covering electrical work, procurement status and open RFIs.",
];

type Tab = "job" | "approvals" | "world" | "context" | "agents" | "audit";

export default function Home() {
  const [status, setStatus] = useState<any>(null);
  const [jobs, setJobs] = useState<JobSummary[]>([]);
  const [sel, setSel] = useState<string | null>(null);
  const [job, setJob] = useState<JobView | null>(null);
  const [pending, setPending] = useState<Approval[]>([]);
  const [audit, setAudit] = useState<AuditEntry[]>([]);
  const [tab, setTab] = useState<Tab>("job");
  const [text, setText] = useState("");
  const [tick, setTick] = useState(0);
  const [conn, setConn] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [menu, setMenu] = useState(false);
  const [advancing, setAdvancing] = useState(false);
  const selRef = useRef<string | null>(null);
  selRef.current = sel;

  const onError = useCallback((e: string) => { setErr(e); setTimeout(() => setErr(null), 7000); }, []);

  const refresh = useCallback(async () => {
    try {
      const [s, js, ap] = await Promise.all([get("/api/status"), get<JobSummary[]>("/api/jobs"), get<Approval[]>("/api/approvals?status=PENDING")]);
      setStatus(s); setJobs(js); setPending(ap);
      if (!selRef.current && js.length) setSel(js[0].id);
      if (selRef.current) setJob(await get<JobView>(`/api/jobs/${selRef.current}`));
      setTick((t) => t + 1);
    } catch (e: any) {
      setConn(false);
    }
  }, []);

  // live updates over SSE, with a debounced refetch
  useEffect(() => {
    let timer: any = null;
    const kick = () => { clearTimeout(timer); timer = setTimeout(refresh, 350); };
    const es = new EventSource(`${API}/api/stream`);
    es.onopen = () => {
      setConn(true);
      get<AuditEntry[]>("/api/audit?limit=800").then(setAudit).catch(() => {});
      refresh();
    };
    es.onerror = () => setConn(false);
    es.onmessage = (m) => {
      const msg = JSON.parse(m.data);
      if (msg.type === "audit") setAudit((a) => (a.length > 1500 ? a.slice(-1200) : a).concat(msg.entry));
      kick();
    };
    return () => { es.close(); clearTimeout(timer); };
  }, [refresh]);

  useEffect(() => { if (sel) get<JobView>(`/api/jobs/${sel}`).then(setJob).catch(() => {}); }, [sel]);

  const createJob = async (instruction: string) => {
    if (!instruction.trim()) return;
    try {
      const j = await post<JobSummary>("/api/jobs", { instruction });
      setText(""); setSel(j.id); setTab("job"); refresh();
    } catch (e: any) { onError(e.message); }
  };

  const advance = async () => {
    setAdvancing(true);
    try { await post("/api/clock/advance", { days: 1 }); } catch (e: any) { onError(e.message); }
    setAdvancing(false);
  };

  const admin = async (path: string, body: any) => {
    setMenu(false);
    try { await post(path, body); } catch (e: any) { onError(e.message); }
  };

  const rec = status?.recovery;
  const showRecovery = rec && rec.jobs?.length > 0 && Date.now() / 1000 - rec.at < 600;
  const jobAudit = audit.filter((a) => a.job_id === sel);

  return (
    <div className="app">
      <header className="top">
        <div className="brand"><span className="dot" />Amber Computer <small>· Project Alpha, 50 MW data center</small></div>
        <span className="spacer" />
        <span className="small muted" title="Groq models by role">
          LLM: <span className={status?.llm === "ok" ? "" : ""} style={{ color: status?.llm === "ok" ? "var(--green)" : "var(--red)" }}>{status?.llm ?? "…"}</span>
          {" · "}retrieval: {status?.retrieval ?? "…"}
        </span>
        <span title={conn ? "live" : "disconnected"} className="conn" style={{ background: conn ? "var(--green)" : "var(--red)" }} />
        <div className="clock">
          <span className="small muted">project date</span><b>{status?.today ?? "…"}</b>
          <button className="btn small primary" disabled={advancing} onClick={advance}>+1 day</button>
        </div>
        <div className="menu">
          <button className="btn small" onClick={() => setMenu(!menu)}>Resilience ▾</button>
          {menu && (
            <div className="pop">
              <button className="btn small" onClick={() => admin("/api/admin/crash", { mode: "now" })}>Crash backend now (it restarts and recovers)</button>
              <button className="btn small" onClick={() => admin("/api/admin/crash", { mode: "after_next_action" })}>Crash right after the next external action</button>
              <button className="btn small" onClick={() => admin("/api/events", { type: "tool_outage", tool: "*", times: 4 })}>Outage: next 4 tool calls fail</button>
              <button className="btn small red" onClick={() => confirm("Wipe all jobs and regenerate the project data?") && admin("/api/admin/reset", {})}>Reset demo</button>
            </div>
          )}
        </div>
      </header>

      <div className="body">
        <aside className="side">
          <div className="new">
            <textarea rows={3} value={text} onChange={(e) => setText(e.target.value)} placeholder="Give Amber a job, the way you'd hand it to a colleague…"
                      onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) createJob(text); }} />
            <div className="row" style={{ marginTop: 8 }}>
              <span className="small muted">Ctrl+Enter</span><span className="spacer" />
              <button className="btn primary" onClick={() => createJob(text)}>Hand it over</button>
            </div>
            <div className="chips">
              {EXAMPLES.map((ex) => <button key={ex} className="chip" onClick={() => setText(ex)}>{ex.length > 64 ? ex.slice(0, 62) + "…" : ex}</button>)}
            </div>
          </div>
          <div className="jobs">
            {jobs.length === 0 && <div className="small muted" style={{ padding: 10 }}>No jobs yet.</div>}
            {jobs.map((j) => {
              const pct = j.progress.total ? Math.round((100 * j.progress.done) / j.progress.total) : 0;
              return (
                <div key={j.id} className={`jobitem ${sel === j.id ? "on" : ""}`} onClick={() => { setSel(j.id); setTab("job"); }}>
                  <div className="row">
                    <span className="mono muted">{j.id}</span>
                    <span className={`badge s-${j.status}`}>{j.status}</span>
                    {j.pending_approvals > 0 && <span className="badge s-PENDING">{j.pending_approvals} to approve</span>}
                  </div>
                  <div className="t">{j.title}</div>
                  <div className="bar"><i style={{ width: `${pct}%` }} /></div>
                  <div className="small muted" style={{ marginTop: 4 }}>{j.progress.done}/{j.progress.total} steps · {j.progress.waiting} waiting</div>
                </div>
              );
            })}
          </div>
        </aside>

        <main className="main">
          <nav className="tabs">
            {([["job", "Job"], ["approvals", "Approvals"], ["world", "World & events"], ["context", "Project context"], ["agents", "Specialists & tools"], ["audit", "Audit log"]] as [Tab, string][]).map(([k, label]) => (
              <button key={k} className={`tab ${tab === k ? "on" : ""}`} onClick={() => setTab(k)}>
                {label}{k === "approvals" && pending.length > 0 && <span className="badge s-PENDING">{pending.length}</span>}
              </button>
            ))}
          </nav>
          <div className="content">
            {showRecovery && (
              <div className="banner">
                <b>Recovered after restart.</b>{" "}
                {rec.jobs.map((j: any) => (
                  <span key={j.job_id} className="small"> {j.job_id}: {j.tasks?.COMPLETED ?? 0} steps done, {j.actions_done} completed action(s) protected from repeating,
                    {" "}{j.interrupted_steps.length} interrupted step(s) resumed{j.waiting_for.length ? `, still waiting for ${j.waiting_for.join(", ")}` : ""}.</span>
                ))}
              </div>
            )}
            {status?.llm && status.llm !== "ok" && status.llm !== "unknown" && <div className="banner warn">Groq: {status.llm}</div>}
            {tab === "job" && (job ? <JobPanel job={job} audit={jobAudit} onError={onError} /> : <div className="empty">Give Amber a job on the left, or pick one of the examples.</div>)}
            {tab === "approvals" && <Approvals items={pending} onError={onError} />}
            {tab === "world" && <World tick={tick} onError={onError} />}
            {tab === "context" && <ProjectContext tick={tick} onError={onError} />}
            {tab === "agents" && <Catalogue />}
            {tab === "audit" && <Timeline entries={audit} showJob />}
          </div>
        </main>
      </div>
      {err && <div className="toast">{err}</div>}
    </div>
  );
}
