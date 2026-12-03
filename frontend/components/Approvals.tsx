"use client";
import { useState } from "react";
import { Approval, post, shortTask } from "@/lib/api";

function ApprovalCard({ a, onError }: { a: Approval; onError: (e: string) => void }) {
  const [edit, setEdit] = useState<any>(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const p = a.payload || {};
  const decide = async (decision: string, extra: any = {}) => {
    setBusy(true);
    try {
      await post(`/api/approvals/${a.id}`, { decision, note: note || undefined, ...extra });
    } catch (e: any) {
      onError(e.message);
    } finally {
      setBusy(false);
    }
  };
  const editable = a.tool === "send_email" ? ["to", "subject", "body"] : a.tool === "update_register" ? ["new_value"] : a.tool === "place_purchase_order" ? ["amount_usd", "need_date"] : [];

  return (
    <div className="card">
      <div className="row">
        <span className={`badge ${a.kind === "decision" ? "s-WAITING" : "s-PENDING"}`}>{a.kind === "decision" ? "QUESTION" : a.tool?.replace(/_/g, " ").toUpperCase()}</span>
        <span className="mono muted">{a.job_id} · {shortTask(a.task_id)} · {a.id}</span>
        <span className="spacer" />
        <span className="small muted">raised {a.created_sim}</span>
      </div>

      {a.kind === "decision" ? (
        <>
          <div style={{ fontWeight: 600, marginTop: 8 }}>{p.question}</div>
          <div className="small muted" style={{ marginTop: 4 }}>{p.context}</div>
        </>
      ) : a.tool === "send_email" ? (
        <div className="kv small" style={{ marginTop: 8 }}>
          <div>To</div><div className="mono">{p.to}</div>
          <div>Subject</div><div>{p.subject}</div>
          <div>About</div><div>{p.ref} · {p.purpose}</div>
          <div>Body</div><div style={{ whiteSpace: "pre-wrap" }}>{p.body}</div>
        </div>
      ) : (
        <pre>{JSON.stringify(p, null, 2)}</pre>
      )}

      {a.reason && <div className="small" style={{ marginTop: 8 }}><span className="muted">Why: </span>{a.reason}</div>}
      {a.evidence?.length > 0 && (
        <div className="small" style={{ marginTop: 4 }}>
          <span className="muted">Evidence: </span>
          {a.evidence.map((e: any, i: number) => <span key={i} className="src" title={typeof e === "object" ? e.quote : ""}>{typeof e === "string" ? e : e.ref}</span>)}
        </div>
      )}

      {edit && (
        <div className="col" style={{ marginTop: 10 }}>
          {editable.map((k) => (
            <label key={k} className="small muted">
              {k}
              {k === "body" ? (
                <textarea rows={6} value={edit[k] ?? ""} onChange={(e) => setEdit({ ...edit, [k]: e.target.value })} />
              ) : (
                <input value={edit[k] ?? ""} onChange={(e) => setEdit({ ...edit, [k]: k === "amount_usd" ? Number(e.target.value) : e.target.value })} />
              )}
            </label>
          ))}
        </div>
      )}

      <div className="row" style={{ marginTop: 10 }}>
        {a.kind === "decision" && p.options?.length > 0 && p.options.map((o: string) => (
          <button key={o} className="btn small" disabled={busy} onClick={() => decide("answer", { note: o })}>{o}</button>
        ))}
        <input style={{ flex: 1, minWidth: 180 }} placeholder={a.kind === "decision" ? "Your answer" : "Note to Amber (optional; a note on reject makes Amber replan)"}
               value={note} onChange={(e) => setNote(e.target.value)} />
        {a.kind === "decision" ? (
          <button className="btn primary" disabled={busy || !note} onClick={() => decide("answer")}>Answer</button>
        ) : (
          <>
            {editable.length > 0 && !edit && <button className="btn" onClick={() => setEdit(Object.fromEntries(editable.map((k) => [k, p[k]])))}>Edit</button>}
            <button className="btn green" disabled={busy} onClick={() => decide("approve", edit ? { edited_payload: edit } : {})}>{edit ? "Approve edited" : "Approve"}</button>
            <button className="btn red" disabled={busy} onClick={() => decide("reject")}>Reject</button>
          </>
        )}
      </div>
    </div>
  );
}

export default function Approvals({ items, onError }: { items: Approval[]; onError: (e: string) => void }) {
  if (!items.length) return <div className="empty">No approvals waiting. Amber asks here before anything irreversible: emails, register edits, purchase orders, and judgement calls.</div>;
  return (
    <div style={{ maxWidth: 900 }}>
      <div className="row" style={{ marginBottom: 10 }}>
        <span className="muted small">The backend enforces every one of these: nothing runs until you decide, and an approved action that Amber later changes needs approval again.</span>
      </div>
      {items.map((a) => <ApprovalCard key={a.id} a={a} onError={onError} />)}
    </div>
  );
}
