"use client";
import { useEffect, useState } from "react";
import { get, post } from "@/lib/api";

export default function World({ tick, onError }: { tick: number; onError: (e: string) => void }) {
  const [w, setW] = useState<any>(null);
  const [kind, setKind] = useState("email");
  const [f, setF] = useState<any>({ sender: "", subject: "", body: "", name: "", folder: "rfis", text: "", activity_id: "", field: "Finish", value: "", note: "", tool: "send_email", times: 4 });
  useEffect(() => { get("/api/world").then(setW).catch((e) => onError(e.message)); }, [tick]);
  const set = (k: string) => (e: any) => setF({ ...f, [k]: e.target.value });
  const inject = async () => {
    try {
      await post("/api/events", { type: kind, ...f, times: Number(f.times) });
    } catch (e: any) {
      onError(e.message);
    }
  };
  if (!w) return <div className="empty">Loading…</div>;
  return (
    <div className="grid2">
      <div>
        <h3 style={{ marginTop: 0 }}>Scripted scenario</h3>
        <div className="small muted" style={{ marginBottom: 8 }}>These arrive when the simulated clock reaches their date. Today is <b>{w.today}</b>.</div>
        {w.scenario.map((e: any) => (
          <div key={e.index} className="card row small">
            <span className="mono">{e.date}</span>
            <span className={`badge ${e.fired ? "s-ok" : ""}`}>{e.fired ? "arrived" : `day ${e.day}`}</span>
            <span>{e.title}</span>
          </div>
        ))}

        <h3>Inject an event</h3>
        <div className="card col">
          <select value={kind} onChange={(e) => setKind(e.target.value)}>
            <option value="email">Email arrives</option>
            <option value="document">Document arrives</option>
            <option value="schedule_change">Schedule changes</option>
            <option value="tool_outage">Tool outage</option>
          </select>
          {kind === "email" && (
            <>
              <input placeholder="from, e.g. o.haddad@gridlink.example" value={f.sender} onChange={set("sender")} />
              <input placeholder="subject, e.g. RE: SUB-108 UPS product data" value={f.subject} onChange={set("subject")} />
              <textarea rows={4} placeholder="body" value={f.body} onChange={set("body")} />
            </>
          )}
          {kind === "document" && (
            <>
              <div className="row" style={{ flexWrap: "nowrap" }}>
                <input placeholder="file name, e.g. sub_108_ups_data.txt" value={f.name} onChange={set("name")} />
                <input placeholder="folder" value={f.folder} onChange={set("folder")} style={{ width: 140 }} />
              </div>
              <textarea rows={4} placeholder="document text" value={f.text} onChange={set("text")} />
            </>
          )}
          {kind === "schedule_change" && (
            <>
              <div className="row" style={{ flexWrap: "nowrap" }}>
                <input placeholder="activity, e.g. PROC-111" value={f.activity_id} onChange={set("activity_id")} />
                <input placeholder="field" value={f.field} onChange={set("field")} />
                <input placeholder="new value, e.g. 2027-07-20" value={f.value} onChange={set("value")} />
              </div>
              <input placeholder="note" value={f.note} onChange={set("note")} />
            </>
          )}
          {kind === "tool_outage" && (
            <div className="row" style={{ flexWrap: "nowrap" }}>
              <input placeholder="tool name (or * for all)" value={f.tool} onChange={set("tool")} />
              <input type="number" value={f.times} onChange={set("times")} style={{ width: 100 }} />
              <span className="small muted">failures</span>
            </div>
          )}
          <button className="btn primary" onClick={inject}>Inject</button>
        </div>
      </div>
      <div>
        <h3 style={{ marginTop: 0 }}>What happened in the world</h3>
        {w.events.length === 0 && <div className="small muted">No events yet. Advance the clock or inject one.</div>}
        {w.events.map((e: any) => (
          <div key={e.id} className="card small">
            <div className="row">
              <span className="mono muted">{e.sim_date}</span>
              <span className="badge">{e.type}</span>
              <span className="muted">{e.source}</span>
              <span className="spacer" />
              {e.routed.length ? <span className="badge s-ok">→ {e.routed.join(", ")}</span> : <span className="badge">no job watching</span>}
            </div>
            <div style={{ marginTop: 4 }}>{e.title}</div>
          </div>
        ))}
      </div>
    </div>
  );
}
