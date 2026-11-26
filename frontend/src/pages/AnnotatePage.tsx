import { useState } from "react";
import { api, Json } from "../api";
import { ErrorBox } from "./common";

// Blind annotation: shows only the request, spans, events, messages and the (synthetic) fact reference served by
// /api/annotation/items/{id}. No ground truth, attribution, evaluation or other annotators' labels are fetched here.
const STATUSES = ["single_root", "multi_root", "non_fatal", "environment", "no_fault", "insufficient"];

export default function AnnotatePage() {
  const [annotator, setAnnotator] = useState(localStorage.getItem("mao_annotator") ?? "");
  const [queue, setQueue] = useState<string[] | null>(null);
  const [item, setItem] = useState<Json | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState("single_root");
  const [roots, setRoots] = useState<string[]>([]);
  const [nonFatal, setNonFatal] = useState<string[]>([]);
  const [evidence, setEvidence] = useState<string[]>([]);
  const [confidence, setConfidence] = useState(3);
  const [rationale, setRationale] = useState("");

  const load = async () => {
    setError(null);
    try {
      localStorage.setItem("mao_annotator", annotator);
      const q = await api.annotationQueue(annotator);
      setQueue(q.pending);
      setItem(q.pending.length ? await api.annotationItem(q.pending[0]) : null);
      setRoots([]); setNonFatal([]); setEvidence([]); setRationale(""); setConfidence(3);
    } catch (e: any) {
      setError(e.message);
    }
  };
  const toggle = (list: string[], set: (x: string[]) => void, id: string) =>
    set(list.includes(id) ? list.filter((x) => x !== id) : [...list, id]);
  const submit = async () => {
    if (!item) return;
    try {
      await api.annotationLabel(item.item_id, { annotator, status, root_span_ids: roots, non_fatal_span_ids: nonFatal,
        evidence_span_ids: evidence, confidence, rationale });
      await load();
    } catch (e: any) {
      setError(e.message);
    }
  };
  return (
    <>
      <h2>Blind annotation</h2>
      <div className="note">You see the task, the trace and the independent (synthetic) fact reference only. Injected-fault
        labels, algorithm rankings and other annotators' labels are never shown. Guideline: docs/v1.2/annotation_guideline.md</div>
      <div className="row" style={{ alignItems: "center" }}>
        <input aria-label="annotator id" placeholder="your annotator id" value={annotator} onChange={(e) => setAnnotator(e.target.value)} />
        <button onClick={load} disabled={!annotator}>Load my queue</button>
        {queue && <span>{queue.length} item(s) pending</span>}
      </div>
      <ErrorBox error={error} />
      {queue && !item && <div className="panel">Nothing left to annotate.</div>}
      {item && (
        <div className="panel">
          <h4 style={{ marginTop: 0 }}>Item {item.item_id} · {item.workflow} · final status {item.final_status}</h4>
          <div><b>Request:</b> {item.request}</div>
          <div><b>Final output:</b> <code>{JSON.stringify(item.final_output)}</code></div>
          <table>
            <thead><tr><th>root</th><th>non-fatal</th><th>evidence</th><th>span</th><th>agent</th><th>operation</th><th>status</th><th>input → output</th></tr></thead>
            <tbody>
              {item.spans.map((s: Json) => (
                <tr key={s.span_id}>
                  <td><input type="checkbox" aria-label={`root ${s.span_id}`} checked={roots.includes(s.span_id)} onChange={() => toggle(roots, setRoots, s.span_id)} /></td>
                  <td><input type="checkbox" checked={nonFatal.includes(s.span_id)} onChange={() => toggle(nonFatal, setNonFatal, s.span_id)} /></td>
                  <td><input type="checkbox" checked={evidence.includes(s.span_id)} onChange={() => toggle(evidence, setEvidence, s.span_id)} /></td>
                  <td><code>{s.span_id.slice(0, 8)}</code></td><td>{s.agent_id}</td><td>{s.operation} [{s.span_kind}]</td>
                  <td>{s.status}{s.error_type ? ` ${s.error_type}` : ""}</td>
                  <td><code style={{ fontSize: 11 }}>{JSON.stringify(s.input)?.slice(0, 160)} → {JSON.stringify(s.output)?.slice(0, 220)}</code></td>
                </tr>
              ))}
            </tbody>
          </table>
          <details><summary>Events ({item.events.length}) · messages ({item.messages.length}) · fact reference ({item.fact_reference.length})</summary>
            <pre style={{ maxHeight: 300, overflow: "auto" }}>{JSON.stringify({ events: item.events, fact_reference: item.fact_reference }, null, 1)}</pre>
          </details>
          <div className="row" style={{ alignItems: "center" }}>
            <select aria-label="label status" value={status} onChange={(e) => setStatus(e.target.value)}>
              {STATUSES.map((x) => <option key={x}>{x}</option>)}
            </select>
            <label>confidence <input type="number" min={1} max={5} value={confidence} onChange={(e) => setConfidence(+e.target.value)} style={{ width: 50 }} /></label>
            <input aria-label="rationale" placeholder="rationale (required)" value={rationale} onChange={(e) => setRationale(e.target.value)} style={{ flex: 1 }} />
            <button onClick={submit} disabled={!rationale.trim()}>Submit label</button>
          </div>
        </div>
      )}
    </>
  );
}
