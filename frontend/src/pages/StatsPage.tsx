import { useEffect, useMemo, useState } from "react";
import { api, Json } from "../api";
import { Chart } from "./common";

export default function StatsPage() {
  const [s, setS] = useState<Json | null>(null);
  const [exp, setExp] = useState("");
  const [runs, setRuns] = useState<Json[]>([]);
  useEffect(() => {
    api.benchmarks().then((b) => setRuns(b.runs));
  }, []);
  useEffect(() => {
    api.stats(exp ? { experiment_id: exp } : {}).then(setS);
  }, [exp]);
  const agentRows = useMemo(() => {
    const m: Record<string, Json> = {};
    for (const r of s?.per_agent ?? []) {
      const k = `${r.agent_id} · ${r.span_kind}`;
      m[k] = r;
    }
    return Object.entries(m).sort();
  }, [s]);
  const latency = useMemo(() => ({
    tooltip: { trigger: "axis" }, legend: { top: 0 }, grid: { left: 160, right: 20, top: 30, bottom: 30 },
    xAxis: { type: "value", name: "ms" },
    yAxis: { type: "category", data: agentRows.map(([k]) => k) },
    series: [
      { name: "avg duration", type: "bar", data: agentRows.map(([, r]) => r.avg_duration_ms) },
      { name: "max duration", type: "bar", data: agentRows.map(([, r]) => r.max_duration_ms) },
    ],
  }), [agentRows]);
  const errors = useMemo(() => ({
    tooltip: {}, grid: { left: 160, right: 20, top: 10, bottom: 30 },
    xAxis: { type: "value" }, yAxis: { type: "category", data: agentRows.map(([k]) => k) },
    series: [{ name: "errors", type: "bar", itemStyle: { color: "#d64545" }, data: agentRows.map(([, r]) => r.error_count) }],
  }), [agentRows]);
  const hist = useMemo(() => {
    const d: number[] = s?.trace_durations ?? [];
    if (!d.length) return null;
    const max = Math.max(...d);
    const bins = 20;
    const w = max / bins || 1;
    const counts = Array(bins).fill(0);
    d.forEach((v) => (counts[Math.min(bins - 1, Math.floor(v / w))] += 1));
    return {
      tooltip: {}, grid: { left: 50, right: 20, top: 10, bottom: 40 },
      xAxis: { type: "category", data: counts.map((_, i) => `${Math.round(i * w)}`), name: "trace duration (ms)", nameLocation: "middle", nameGap: 28 },
      yAxis: { type: "value" }, series: [{ type: "bar", data: counts }],
    };
  }, [s]);
  if (!s) return <div className="muted">loading…</div>;
  return (
    <>
      <div className="panel">
        <div className="row" style={{ alignItems: "center" }}>
          <h3 style={{ margin: 0 }}>Cost / latency / errors</h3>
          <select value={exp} onChange={(e) => setExp(e.target.value)}>
            <option value="">all traces</option>
            {runs.map((r) => <option key={r.id} value={r.id}>{r.name} · {r.id}</option>)}
          </select>
        </div>
        <div className="small muted">{s.note}. Status: {JSON.stringify(s.status_counts)} · outcomes: {JSON.stringify(s.outcome_counts)}</div>
      </div>
      <div className="row">
        <div className="panel col"><h3>Span latency by agent & kind (monotonic ms)</h3><Chart option={latency} height={Math.max(300, agentRows.length * 26)} /></div>
        <div className="panel col"><h3>Errors by agent & kind</h3><Chart option={errors} height={Math.max(300, agentRows.length * 26)} /></div>
      </div>
      <div className="row">
        <div className="panel col"><h3>Trace duration distribution</h3>{hist ? <Chart option={hist} height={280} /> : <div className="muted">no data</div>}</div>
        <div className="panel col">
          <h3>Tokens & cost</h3>
          <table>
            <thead><tr><th>agent · kind</th><th>spans</th><th>input tok</th><th>output tok</th><th>cost</th><th>spans w/ tokens</th><th>spans w/ cost</th></tr></thead>
            <tbody>{agentRows.map(([k, r]) => <tr key={k}><td>{k}</td><td>{r.span_count}</td><td>{r.input_tokens ?? "null"}</td><td>{r.output_tokens ?? "null"}</td><td>{r.cost ?? "null"}</td><td>{r.token_known_spans}</td><td>{r.cost_known_spans}</td></tr>)}</tbody>
          </table>
          <div className="note">Mock runs report no tokens or cost (null). DeepSeek runs report real token usage; cost stays null unless a price is configured.</div>
        </div>
      </div>
    </>
  );
}
