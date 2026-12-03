import type { ReactNode } from "react";

// Minimal, safe markdown renderer (no HTML injection): headings, lists, tables, bold, code.
function inline(text: string, key: number): ReactNode {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\])/g);
  return (
    <span key={key}>
      {parts.map((p, i) => {
        if (p.startsWith("**") && p.endsWith("**")) return <b key={i}>{p.slice(2, -2)}</b>;
        if (p.startsWith("`") && p.endsWith("`")) return <code key={i}>{p.slice(1, -1)}</code>;
        if (/^\[[^\]]+\]$/.test(p) && /[.!:]|mail|p\.\d|SUB-|PO-|xlsx|pdf/i.test(p)) return <span key={i} className="src">{p.slice(1, -1)}</span>;
        return p;
      })}
    </span>
  );
}

export default function Markdown({ text }: { text: string }) {
  const lines = text.split("\n");
  const out: ReactNode[] = [];
  let i = 0;
  while (i < lines.length) {
    const l = lines[i];
    if (/^\s*\|/.test(l)) {
      const rows: string[][] = [];
      while (i < lines.length && /^\s*\|/.test(lines[i])) {
        if (!/^\s*\|[\s:-|]+\|\s*$/.test(lines[i])) rows.push(lines[i].trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim()));
        i++;
      }
      out.push(
        <table className="table" key={i}>
          <thead><tr>{rows[0]?.map((c, j) => <th key={j}>{inline(c, j)}</th>)}</tr></thead>
          <tbody>{rows.slice(1).map((r, k) => <tr key={k}>{r.map((c, j) => <td key={j}>{inline(c, j)}</td>)}</tr>)}</tbody>
        </table>
      );
      continue;
    }
    if (/^\s*([-*]|\d+\.)\s+/.test(l)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*([-*]|\d+\.)\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*([-*]|\d+\.)\s+/, ""));
        i++;
      }
      out.push(<ul key={i}>{items.map((it, k) => <li key={k}>{inline(it, k)}</li>)}</ul>);
      continue;
    }
    const h = l.match(/^(#{1,4})\s+(.*)/);
    if (h) out.push(h[1].length <= 2 ? <h2 key={i}>{inline(h[2], 0)}</h2> : <h3 key={i}>{inline(h[2], 0)}</h3>);
    else if (l.trim()) out.push(<p key={i}>{inline(l, 0)}</p>);
    i++;
  }
  return <div className="report">{out}</div>;
}
