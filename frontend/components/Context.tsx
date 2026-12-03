"use client";
import { useEffect, useState } from "react";
import { get } from "@/lib/api";

const REGISTERS = ["submittals", "schedule", "vendors", "purchase_orders", "rfis"];

export function ProjectContext({ tick, onError }: { tick: number; onError: (e: string) => void }) {
  const [view, setView] = useState("register:submittals");
  const [rows, setRows] = useState<any[]>([]);
  const [docs, setDocs] = useState<any[]>([]);
  const [doc, setDoc] = useState<any[] | null>(null);
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<any[] | null>(null);

  useEffect(() => { get("/api/context/documents").then(setDocs).catch(() => {}); }, [tick]);
  useEffect(() => {
    const [kind, name] = view.split(":");
    const path = kind === "register" ? `/api/context/registers/${name}` : kind === "mail" ? "/api/context/mail" : "/api/context/changes";
    get(path).then(setRows).catch((e) => onError(e.message));
  }, [view, tick]);

  const cols = rows.length ? Object.keys(rows[0]).filter((k) => !["job_id", "idem_key", "created_at"].includes(k)) : [];
  return (
    <div className="split">
      <div style={{ minWidth: 0 }}>
        <div className="row" style={{ marginBottom: 10 }}>
          {REGISTERS.map((r) => (
            <button key={r} className={`btn small ${view === `register:${r}` ? "primary" : ""}`} onClick={() => setView(`register:${r}`)}>{r.replace("_", " ")}</button>
          ))}
          <button className={`btn small ${view === "mail:" ? "primary" : ""}`} onClick={() => setView("mail:")}>mailbox</button>
          <button className={`btn small ${view === "changes:" ? "primary" : ""}`} onClick={() => setView("changes:")}>register changes</button>
        </div>
        <div className="card" style={{ overflow: "auto", maxHeight: "72vh", padding: 0 }}>
          <table className="table">
            <thead><tr>{cols.map((c) => <th key={c}>{c}</th>)}</tr></thead>
            <tbody>
              {rows.map((r, i) => (
                <tr key={i}>{cols.map((c) => <td key={c} className={c === "_source" ? "mono muted" : ""}>{String(r[c] ?? "")}</td>)}</tr>
              ))}
            </tbody>
          </table>
          {rows.length === 0 && <div className="empty">Empty.</div>}
        </div>
      </div>
      <div style={{ minWidth: 0 }}>
        <h3 style={{ marginTop: 0 }}>Search everything (BM25 + embeddings)</h3>
        <div className="row" style={{ flexWrap: "nowrap" }}>
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="e.g. short-circuit rating"
                 onKeyDown={(e) => e.key === "Enter" && get(`/api/search?q=${encodeURIComponent(q)}`).then(setHits)} />
          <button className="btn" onClick={() => get(`/api/search?q=${encodeURIComponent(q)}`).then(setHits)}>Search</button>
        </div>
        {hits?.map((h, i) => (
          <div key={i} className="card small"><span className="src">{h.ref}</span> <span className="muted">{h.score}</span><div>{h.text}</div></div>
        ))}
        <h3>Documents</h3>
        {docs.filter((d) => d.format !== "xlsx").map((d) => (
          <div key={d.path} className="row small" style={{ padding: "3px 0" }}>
            <span className="badge">{d.type}</span>
            <a href="#" onClick={(e) => { e.preventDefault(); get(`/api/context/document?path=${encodeURIComponent(d.path)}`).then(setDoc); }}>{d.path}</a>
          </div>
        ))}
        {doc && (
          <div className="card" style={{ marginTop: 10 }}>
            <div className="row"><span className="spacer" /><button className="btn small" onClick={() => setDoc(null)}>close</button></div>
            {doc.map((p) => <div key={p.ref}><span className="src">{p.ref}</span><pre>{p.text}</pre></div>)}
          </div>
        )}
      </div>
    </div>
  );
}

export function Catalogue() {
  const [c, setC] = useState<any>(null);
  useEffect(() => { get("/api/catalogue").then(setC); }, []);
  if (!c) return <div className="empty">Loading…</div>;
  return (
    <div className="grid2">
      <div>
        <h3 style={{ marginTop: 0 }}>Specialist agents</h3>
        {c.specialists.map((s: any) => (
          <div key={s.id} className="card">
            <div className="row"><b>{s.name}</b><span className={`badge ${s.real ? "s-ok" : ""}`}>{s.real ? "real (LLM)" : "mock"}</span><span className="spacer" /><span className="mono muted">{s.tool}</span></div>
            <div className="small" style={{ marginTop: 4 }}>{s.description}</div>
            <div className="small muted" style={{ marginTop: 4 }}>in: {Object.entries(s.inputs).map(([k, v]) => `${k} (${v})`).join(", ")}</div>
            <div className="small muted">out: {s.outputs}</div>
          </div>
        ))}
      </div>
      <div>
        <h3 style={{ marginTop: 0 }}>Tools the planner can use</h3>
        <table className="table">
          <thead><tr><th>Tool</th><th>Permission</th><th>What it does</th></tr></thead>
          <tbody>
            {c.tools.filter((t: any) => t.category !== "specialist").map((t: any) => (
              <tr key={t.name}>
                <td className="mono">{t.name}</td>
                <td><span className={`badge ${t.permission === "approval" ? "s-PENDING" : t.permission === "auto" ? "s-RUNNING" : "s-ok"}`}>{t.permission}</span></td>
                <td className="small">{t.description}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
