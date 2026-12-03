"use client";
import { useState } from "react";
import { AuditEntry, JobView, Task, post, shortTask } from "@/lib/api";
import Markdown from "./Markdown";
import Timeline from "./Timeline";

function Sources({ list }: { list?: string[] }) {
  if (!list?.length) return null;
  return <span>{list.map((s, i) => <span key={i} className="src">{s}</span>)}</span>;
}

function TaskCard({ t }: { t: Task }) {
  const o = t.output || {};
  return (
    <div className={`card task ${t.origin === "replan" ? "replan" : ""}`}>
      <div className="n">{shortTask(t.id)}</div>
      <div style={{ minWidth: 0 }}>
        <div className="title">{t.title}</div>
        <div className="small muted">{t.description}</div>
        <div className="row small muted" style={{ marginTop: 4 }}>
          {t.deps.length > 0 && <span>after {t.deps.map(shortTask).join(", ")}</span>}
          {t.tools.length > 0 && <span className="mono">· {t.tools.join(", ")}</span>}
          {t.origin === "replan" && <span className="badge s-WAITING">added by replan</span>}
          {t.attempts > 1 && <span className="badge">attempt {t.attempts}</span>}
        </div>
        {o.summary && <div style={{ marginTop: 8 }}>{o.summary}</div>}
        {t.error && t.status !== "COMPLETED" && <div className="small" style={{ color: "var(--red)", marginTop: 4 }}>{t.error}</div>}
        {(o.findings?.length || o.missing?.length || o.approvals?.length || o.waits?.length || o.outputs) && (
          <details>
            <summary>details</summary>
            {o.findings?.length > 0 && (
              <>
                <h3>Findings</h3>
                <ul>{o.findings.map((f: any, i: number) => <li key={i}>{f.claim} <Sources list={f.sources} /></li>)}</ul>
              </>
            )}
            {o.missing?.length > 0 && (
              <>
                <h3>Missing information</h3>
                <ul>{o.missing.map((m: any, i: number) => <li key={i} style={{ color: "var(--amber)" }}>{typeof m === "string" ? m : JSON.stringify(m)}</li>)}</ul>
              </>
            )}
            {o.approvals?.length > 0 && (
              <>
                <h3>Approvals</h3>
                {o.approvals.map((a: any) => (
                  <div key={a.id} className="row small">
                    <span className={`badge s-${a.status}`}>{a.status}</span>
                    <span className="mono">{a.tool ?? "question"}</span>
                    <span>{a.about}</span>
                    {a.note && <span className="muted">"{a.note}"</span>}
                  </div>
                ))}
              </>
            )}
            {o.waits?.length > 0 && (
              <>
                <h3>Waiting for replies</h3>
                {o.waits.map((w: any) => (
                  <div key={w.id} className="row small">
                    <span className={`badge s-${w.status}`}>{w.status}</span> {w.ref} from <span className="mono">{w.from}</span>
                  </div>
                ))}
              </>
            )}
            {o.outputs && <pre>{JSON.stringify(o.outputs, null, 2)}</pre>}
          </details>
        )}
      </div>
      <span className={`badge s-${t.status}`}>{t.status.replace("_", " ")}</span>
    </div>
  );
}

export default function JobPanel({ job, audit, onError }: { job: JobView; audit: AuditEntry[]; onError: (e: string) => void }) {
  const [msg, setMsg] = useState("");
  const g = job.goal || {};
  const send = async () => {
    if (!msg.trim()) return;
    try {
      await post(`/api/jobs/${job.id}/message`, { text: msg });
      setMsg("");
    } catch (e: any) {
      onError(e.message);
    }
  };
  return (
    <div className="split">
      <div style={{ minWidth: 0 }}>
        <div className="row">
          <span className="mono muted">{job.id}</span>
          <span className={`badge s-${job.status}`}>{job.status}</span>
          {job.busy && <span className="badge s-RUNNING">working…</span>}
          <span className="small muted">received {job.created_sim} · {job.replans} replans</span>
          <span className="spacer" />
          {job.status === "ERROR" && <button className="btn small" onClick={() => post(`/api/jobs/${job.id}/resume`).catch((e) => onError(e.message))}>Resume job</button>}
        </div>
        <h2 style={{ marginTop: 6 }}>{job.title}</h2>
        <div className="muted">“{job.instruction}”</div>

        {g.goal && (
          <>
            <h3>Understanding</h3>
            <div className="card kv small">
              <div>Goal</div><div>{g.goal}</div>
              {g.deliverables?.length > 0 && <><div>Deliverables</div><div>{g.deliverables.join(" · ")}</div></>}
              {g.constraints?.length > 0 && <><div>Constraints</div><div>{g.constraints.join(" · ")}</div></>}
              {g.assumptions?.length > 0 && <><div>Assumptions</div><div>{g.assumptions.join(" · ")}</div></>}
              {g.unknowns?.length > 0 && <><div>Unknowns</div><div style={{ color: "var(--amber)" }}>{g.unknowns.join(" · ")}</div></>}
            </div>
          </>
        )}

        <h3>Plan ({job.tasks.filter((t) => t.status === "COMPLETED").length}/{job.tasks.length} done)</h3>
        {job.tasks.length === 0 && <div className="card muted">Planning…</div>}
        {job.tasks.map((t) => <TaskCard key={t.id} t={t} />)}

        {job.conflicts.length > 0 && (
          <>
            <h3>Specialist disagreements</h3>
            {job.conflicts.map((c) => (
              <div className="card" key={c.id}>
                <div className="row">
                  <b>{c.subject}</b><span className="muted">{c.aspect.replace("_", " ")}</span>
                  <span className="spacer" /><span className={`badge s-${c.status}`}>{c.status}</span>
                </div>
                {c.positions.filter((p: any) => p.agent).map((p: any, i: number) => (
                  <div key={i} className="small" style={{ marginTop: 6 }}>
                    <span className={`badge ${p.stance === "positive" ? "s-ok" : "s-FAILED"}`}>{p.agent}: {p.stance}</span> {p.claim}
                    <div>{(p.evidence || []).slice(0, 4).map((e: any, j: number) => <span key={j} className="src" title={e.quote}>{e.ref}{e.verified ? " ✓" : ""}</span>)}</div>
                  </div>
                ))}
                {c.positions.find((p: any) => p.reassessment) && (
                  <div className="small muted" style={{ marginTop: 6 }}>
                    After reassessment: {c.positions.find((p: any) => p.reassessment).reassessment.map((r: any) => `${r.agent} → ${r.stance}`).join(", ")}
                  </div>
                )}
                {c.resolution && <div className="small" style={{ marginTop: 6, color: "var(--green)" }}>{c.resolution}</div>}
              </div>
            ))}
          </>
        )}

        {job.report_md && (
          <>
            <h3>Close-out report</h3>
            <div className="card"><Markdown text={job.report_md} /></div>
          </>
        )}
      </div>

      <div style={{ minWidth: 0 }}>
        <h3 style={{ marginTop: 0 }}>Message Amber about this job</h3>
        <div className="row" style={{ flexWrap: "nowrap" }}>
          <input value={msg} onChange={(e) => setMsg(e.target.value)} onKeyDown={(e) => e.key === "Enter" && send()}
                 placeholder="e.g. Also copy Dana on any escalation" />
          <button className="btn" onClick={send}>Send</button>
        </div>
        <h3>Specialist calls ({job.specialist_calls.length})</h3>
        {job.specialist_calls.length === 0 && <div className="small muted">None yet.</div>}
        {job.specialist_calls.map((s) => (
          <details key={s.id} className="card small">
            <summary style={{ color: "var(--text)" }}>
              <span className={`badge ${s.output.real ? "s-ok" : ""}`}>{s.output.real ? "real" : "mock"}</span> <b>{s.agent}</b> · {s.mode} · {s.output.summary?.slice(0, 120)}
            </summary>
            <pre>{JSON.stringify(s.output.data, null, 2)}</pre>
          </details>
        ))}
        <h3>Audit trail</h3>
        <Timeline entries={audit} />
      </div>
    </div>
  );
}
