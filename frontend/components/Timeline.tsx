"use client";
import { useState } from "react";
import { AuditEntry, shortTask, timeOf } from "@/lib/api";

export default function Timeline({ entries, showJob = false }: { entries: AuditEntry[]; showJob?: boolean }) {
  const [hideLlm, setHideLlm] = useState(true);
  const [open, setOpen] = useState<number | null>(null);
  const shown = entries.filter((e) => !hideLlm || !["llm_call", "llm_rate_limit", "tool_result"].includes(e.kind));
  return (
    <div>
      <div className="row" style={{ marginBottom: 8 }}>
        <label className="row small muted" style={{ gap: 6 }}>
          <input type="checkbox" style={{ width: "auto" }} checked={hideLlm} onChange={(e) => setHideLlm(e.target.checked)} />
          hide LLM calls and raw tool results
        </label>
        <span className="spacer" />
        <span className="small muted">{shown.length} entries</span>
      </div>
      <div className="timeline">
        {shown.length === 0 && <div className="empty">Nothing yet.</div>}
        {[...shown].reverse().map((e) => (
          <div key={e.id} className={`ev k-${e.kind}`} onClick={() => setOpen(open === e.id ? null : e.id)} style={{ cursor: e.details ? "pointer" : "default" }}>
            <div className="when">{e.sim_date.slice(5)} {timeOf(e.ts)}</div>
            <div className={`actor a-${e.actor}`}>{e.actor}</div>
            <div className="mono muted">{showJob ? e.job_id ?? "" : shortTask(e.task_id)}</div>
            <div>
              <span className="msg">{e.message}</span>
              {open === e.id && e.details && <pre>{JSON.stringify(e.details, null, 2)}</pre>}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
