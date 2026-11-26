import { useEffect, useMemo, useState } from "react";
import { api, fmtMs, fmtPct, short, Json } from "../api";
import { go } from "../App";
import { Chart, Chip, ErrorBox } from "./common";

const ci = (c?: Json) => (c && c.mean != null ? `${fmtPct(c.mean)} [${fmtPct(c.lo)}, ${fmtPct(c.hi)}] n=${c.n}` : "—");

export default function BenchmarksPage({ runId }: { runId?: string }) {
  const [list, setList] = useState<Json | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [form, setForm] = useState({ split: "dev", seeds: "1", provider: "mock", limit: "", counterfactual: false });
  const [gate, setGate] = useState({ baseline: "", candidate: "" });
  const [gateRes, setGateRes] = useState<Json | null>(null);
  const load = () => api.benchmarks().then(setList).catch((e) => setError(e.message));
  useEffect(() => {
    load();
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, []);
  const start = async () => {
    setError(null);
    try {
      await api.startBenchmark({
        split: form.split, provider: form.provider, counterfactual: form.counterfactual,
        seeds: form.seeds.split(",").map((s) => parseInt(s.trim(), 10)).filter((x) => !isNaN(x)),
        limit: form.limit ? parseInt(form.limit, 10) : null,
      });
      load();
    } catch (e: any) {
      setError(e.message);
    }
  };
  const runGate = async () => {
    setError(null);
    try {
      setGateRes(await api.gate(gate.baseline, gate.candidate));
    } catch (e: any) {
      setError(e.message);
    }
  };
  if (runId) return <BenchmarkDetail runId={runId} />;
  const runs: Json[] = list?.runs ?? [];
  return (
    <>
      <div className="panel">
        <h3>Start a benchmark</h3>
        <div className="row small" style={{ alignItems: "flex-end" }}>
          <div><label>split</label><select value={form.split} onChange={(e) => setForm({ ...form, split: e.target.value })}>{["dev", "calibration", "test", "stress"].map((s) => <option key={s}>{s}</option>)}</select></div>
          <div><label>seeds</label><input value={form.seeds} onChange={(e) => setForm({ ...form, seeds: e.target.value })} style={{ width: 80 }} /></div>
          <div><label>provider</label><select value={form.provider} onChange={(e) => setForm({ ...form, provider: e.target.value })}><option>mock</option><option>deepseek</option><option>ollama</option></select></div>
          <div><label>limit</label><input value={form.limit} placeholder="all" onChange={(e) => setForm({ ...form, limit: e.target.value })} style={{ width: 60 }} /></div>
          <label><input type="checkbox" checked={form.counterfactual} onChange={(e) => setForm({ ...form, counterfactual: e.target.checked })} /> graph+counterfactual</label>
          <button onClick={start}>Start</button>
        </div>
        <ErrorBox error={error} />
        {(list?.jobs ?? []).filter((j: Json) => j.status !== "done").map((j: Json) => (
          <div key={j.job_id} className="small">job {short(j.job_id)} <Chip v={j.status} /> {j.error}</div>
        ))}
      </div>
      <div className="panel">
        <h3>Regression gate (paired comparison, frozen thresholds)</h3>
        <div className="row small" style={{ alignItems: "flex-end" }}>
          <div><label>baseline run</label><select value={gate.baseline} onChange={(e) => setGate({ ...gate, baseline: e.target.value })}><option value="">—</option>{runs.map((r) => <option key={r.id} value={r.id}>{r.name} · {r.id}</option>)}</select></div>
          <div><label>candidate run</label><select value={gate.candidate} onChange={(e) => setGate({ ...gate, candidate: e.target.value })}><option value="">—</option>{runs.map((r) => <option key={r.id} value={r.id}>{r.name} · {r.id}</option>)}</select></div>
          <button onClick={runGate} disabled={!gate.baseline || !gate.candidate}>Compare</button>
        </div>
        {gateRes && (
          <>
            <div style={{ margin: "8px 0" }}>
              <Chip v={gateRes.passed ? "pass" : "fail"} label={gateRes.passed ? "GATE PASSED" : "GATE FAILED"} />
              <span className="small"> paired samples: {gateRes.paired_samples} · significant improvements claimed: {gateRes.claims.join(", ") || "none"}</span>
            </div>
            {gateRes.fatal.map((f: string) => <div key={f} className="err-box">{f}</div>)}
            <table>
              <thead><tr><th>metric</th><th>role</th><th>status</th><th>n</th><th>baseline</th><th>candidate</th><th>paired diff [95% CI]</th><th>McNemar p</th></tr></thead>
              <tbody>
                {gateRes.checks.map((c: Json) => (
                  <tr key={c.metric}>
                    <td>{c.metric}</td><td>{c.role}</td><td><Chip v={c.status === "PASS" ? "pass" : c.status === "FAIL" ? "fail" : "not_applicable"} label={c.status} /></td>
                    <td>{c.n ?? ""}</td>
                    <td>{c.baseline_mean != null ? c.baseline_mean.toFixed(3) : c.baseline != null ? Number(c.baseline).toFixed(1) : ""}</td>
                    <td>{c.candidate_mean != null ? c.candidate_mean.toFixed(3) : c.candidate != null ? Number(c.candidate).toFixed(1) : ""}</td>
                    <td>{c.diff ? `${c.diff.mean_diff.toFixed(3)} [${c.diff.lo.toFixed(3)}, ${c.diff.hi.toFixed(3)}]` : c.ratio != null ? `ratio ${c.ratio.toFixed(3)} (max ${c.max_ratio})` : c.reason ?? ""}</td>
                    <td>{c.mcnemar ? c.mcnemar.p_value.toFixed(4) : ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="note">{gateRes.note}</div>
          </>
        )}
      </div>
      <div className="panel">
        <h3>Benchmark runs</h3>
        <table>
          <thead><tr><th>id</th><th>name</th><th>split</th><th>dataset version</th><th>provider/model</th><th>seeds</th><th>records</th><th>task success</th><th>graph top-1</th><th>git</th><th>created</th></tr></thead>
          <tbody>
            {runs.map((r) => (
              <tr key={r.id} className="click" onClick={() => go(`/benchmarks/${r.id}`)}>
                <td className="small">{r.id}</td><td>{r.name}</td><td>{r.split}</td><td className="small">{r.dataset_version}</td>
                <td className="small">{r.config?.provider} / {r.config?.model}</td><td>{(r.config?.seeds ?? []).join(",")}</td>
                <td>{r.summary?.n_records}</td><td className="small">{ci(r.summary?.metrics?.task_success?.pass_rate)}</td>
                <td className="small">{fmtPct(r.summary?.attribution?.graph?.top1)}</td><td className="small">{short(r.git_sha, 10)}</td><td className="small">{r.created_at}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function BenchmarkDetail({ runId }: { runId: string }) {
  const [r, setR] = useState<Json | null>(null);
  useEffect(() => {
    api.benchmark(runId).then(setR);
  }, [runId]);
  const methods = useMemo(() => Object.keys(r?.summary?.attribution ?? {}), [r]);
  const chart = useMemo(() => {
    if (!r) return null;
    const att = r.summary.attribution;
    const types = Array.from(new Set(methods.flatMap((m) => Object.keys(att[m].by_fault_type))));
    return {
      tooltip: { trigger: "axis" }, legend: { top: 0 },
      grid: { left: 50, right: 20, top: 40, bottom: 60 },
      xAxis: { type: "category", data: types, axisLabel: { rotate: 20 } },
      yAxis: { type: "value", min: 0, max: 1, name: "Top-1" },
      series: methods.map((m) => ({ name: m, type: "bar", data: types.map((t) => att[m].by_fault_type[t]?.top1 ?? null) })),
    };
  }, [r, methods]);
  if (!r) return <div className="muted">loading…</div>;
  const s = r.summary;
  return (
    <>
      <div className="panel">
        <a onClick={() => go("/benchmarks")}>← all runs</a>
        <h3>{r.name} <span className="small muted">{r.id}</span></h3>
        <div className="kv small">
          <div>dataset</div><div>{r.dataset_version} ({s.n_samples} samples × seeds {s.seeds.join(",")} = {s.n_records} records)</div>
          <div>provider / model</div><div>{r.config.provider} / {r.config.model} {r.config.mock ? <Chip v="inconclusive" label="MOCK (deterministic, not a language model)" /> : <Chip v="ok" label="real model" />}</div>
          <div>git</div><div>{r.git_sha}</div>
          <div>gates sha256</div><div>{r.config.gates_sha256}</div>
          <div>status</div><div>evaluation_status={r.config.evaluation_status}, human_approved={String(r.config.human_approved)}</div>
          <div>latency</div><div>p50 {fmtMs(s.latency_ms.p50)} · p95 {fmtMs(s.latency_ms.p95)}</div>
          <div>cost</div><div>{s.cost.total == null ? "unknown (no pricing configured → null, not 0)" : s.cost.total} · input tokens {s.tokens.input_total ?? "null"}</div>
        </div>
      </div>
      <div className="row">
        <div className="panel col">
          <h3>Evaluation metrics (pass rate, bootstrap 95% CI)</h3>
          <table>
            <thead><tr><th>metric</th><th>category</th><th>pass rate</th><th>n/a</th><th>inconclusive</th></tr></thead>
            <tbody>{Object.entries(s.metrics).map(([m, v]: [string, any]) => <tr key={m}><td>{m}</td><td>{v.category}</td><td className="small">{ci(v.pass_rate)}</td><td>{v.n_not_applicable}</td><td>{v.n_inconclusive}</td></tr>)}</tbody>
          </table>
        </div>
        <div className="panel col">
          <h3>Root-cause attribution</h3>
          <table>
            <thead><tr><th>method</th><th>Top-1</th><th>Top-3</th><th>MRR</th><th>recall@3</th><th>agent Top-1</th><th>missed</th><th>clean FP</th><th>unknown</th></tr></thead>
            <tbody>{methods.map((m) => { const a = s.attribution[m]; return <tr key={m}><td>{m}</td><td className="small">{ci(a.top1_ci)}</td><td>{fmtPct(a.top3)}</td><td>{a.mrr?.toFixed(3)}</td><td>{fmtPct(a.recall_at_3)}</td><td>{fmtPct(a.agent_top1)}</td><td>{fmtPct(a.missed_as_no_fault_rate)}</td><td>{fmtPct(a.false_positive_rate_clean)}</td><td>{fmtPct(a.unknown_rate_faulty)}</td></tr>; })}</tbody>
          </table>
          {chart && <Chart option={chart} height={300} />}
        </div>
      </div>
      <div className="panel">
        <h3>Sample-level results</h3>
        <table>
          <thead><tr><th>sample</th><th>seed</th><th>scenario</th><th>expected → actual</th><th>faults</th><th>graph rank</th><th>earliest rank</th><th>failed metrics</th><th>duration</th><th>trace</th></tr></thead>
          <tbody>
            {r.samples.map((x: Json) => (
              <tr key={`${x.sample_id}-${x.seed}`}>
                <td>{x.sample_id}</td><td>{x.seed}</td><td className="small">{x.scenario_id}</td>
                <td><Chip v={x.expected_outcome === x.outcome ? "pass" : "fail"} label={`${x.expected_outcome} → ${x.outcome}`} /></td>
                <td className="small">{x.triggered_faults.join(", ")}</td>
                <td>{x.attribution.graph?.has_fault ? x.attribution.graph.rank ?? "miss" : x.attribution.graph?.false_positive ? "FP" : ""}</td>
                <td>{x.attribution.earliest_error?.has_fault ? x.attribution.earliest_error.rank ?? "miss" : ""}</td>
                <td className="small">{Object.entries(x.metrics).filter(([, v]: any) => v.verdict === "fail").map(([k]) => k).join(", ")}</td>
                <td>{fmtMs(x.duration_ms)}</td>
                <td><a onClick={() => go(`/trace/${x.trace_id}`)}>{short(x.trace_id)}</a></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}
