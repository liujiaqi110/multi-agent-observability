import { useEffect, useState } from "react";
import { api, Json } from "../api";
import { Chip, JsonView } from "./common";

export default function AuditPage() {
  const [a, setA] = useState<Json | null>(null);
  const [meta, setMeta] = useState<Json | null>(null);
  useEffect(() => {
    api.audit().then(setA);
    api.meta().then(setMeta);
  }, []);
  if (!a) return <div className="muted">running audit…</div>;
  return (
    <>
      <div className="panel">
        <h3>Data isolation / leakage audit <Chip v={a.passed ? "pass" : "fail"} label={a.passed ? "PASSED" : "FINDINGS"} /></h3>
        {a.findings.map((f: Json, i: number) => <div key={i} className="err-box">[{f.severity}] {f.issue}</div>)}
        <ul className="small">{a.limitations.map((l: string) => <li key={l}>{l}</li>)}</ul>
        <JsonView value={a.checks} />
      </div>
      {meta && (
        <div className="panel">
          <h3>Metric rubrics (denominator, scope, missing-value rule)</h3>
          <table>
            <thead><tr><th>metric</th><th>category</th><th>applies when</th><th>denominator</th><th>pass</th><th>missing</th></tr></thead>
            <tbody>{Object.entries(meta.metric_rubrics).map(([k, r]: [string, any]) => <tr key={k}><td>{k}</td><td>{r.category}</td><td>{r.applies}</td><td>{r.denominator}</td><td>{r.pass}</td><td>{r.missing}</td></tr>)}</tbody>
          </table>
          <div className="small muted">gates sha256: {meta.gates_sha256} · datasets: {JSON.stringify(meta.datasets)}</div>
        </div>
      )}
    </>
  );
}
