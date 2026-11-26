import { useEffect, useState } from "react";
import { api, fmtMs, short, Json } from "../api";
import { go } from "../App";
import { Chip, ErrorBox } from "./common";

const FAULT_TYPES = ["timeout", "tool_error", "invalid_args", "wrong_fact", "duplicate_call", "corrupt_message"];
const TARGETS: Record<string, string[]> = {
  researcher: ["search_flights", "search_hotels", "search_attractions", "budget_request"],
  budget: ["calc_budget", "plan_request"],
  planner: ["review_request"],
  reviewer: ["check_constraints", "verify_fact"],
  supervisor: ["place_hold"],
};

export default function RunsPage() {
  const [meta, setMeta] = useState<Json | null>(null);
  const [split, setSplit] = useState("dev");
  const [samples, setSamples] = useState<Json[]>([]);
  const [sampleId, setSampleId] = useState("");
  const [request, setRequest] = useState(
    "Plan a 3-day trip from Tokyo to Seoul for 2 travelers with a total budget of 2500 USD. Interests: food. Hotel at least 3 stars.",
  );
  const [mode, setMode] = useState<"sample" | "custom">("sample");
  const [provider, setProvider] = useState("mock");
  const [inject, setInject] = useState(true);
  const [faults, setFaults] = useState<Json[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [traces, setTraces] = useState<Json[]>([]);
  const [total, setTotal] = useState(0);
  const [filter, setFilter] = useState({ status: "", showReplays: false });

  useEffect(() => {
    api.meta().then(setMeta).catch((e) => setError(String(e)));
  }, []);
  useEffect(() => {
    api.samples(split)
      .then((s) => {
        setSamples(s);
        setSampleId(s[0]?.sample_id ?? "");
      })
      .catch((e) => setError(String(e)));
  }, [split]);
  const load = () => {
    const q: Record<string, any> = { limit: 200, include_replays: filter.showReplays };
    if (filter.status) q.status = filter.status;
    api.traces(q)
      .then((r) => {
        setTraces(r.items);
        setTotal(r.total);
      })
      .catch((e) => setError(String(e)));
  };
  useEffect(load, [filter]);

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      const body: Json = { provider, seed: 1, faults };
      if (mode === "sample") Object.assign(body, { split, sample_id: sampleId, inject_sample_faults: inject });
      else body.request = request;
      const r = await api.run(body);
      go(`/trace/${r.trace_id}`);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  const sample = samples.find((s) => s.sample_id === sampleId);

  return (
    <>
      <div className="panel">
        <h3>Launch a multi-agent run</h3>
        <div className="row">
          <div className="col">
            <div className="field">
              <label>Input</label>
              <select value={mode} onChange={(e) => setMode(e.target.value as any)}>
                <option value="sample">Dataset sample</option>
                <option value="custom">Custom request</option>
              </select>
            </div>
            {mode === "sample" ? (
              <>
                <div className="field row">
                  <div>
                    <label>Split</label>
                    <select value={split} onChange={(e) => setSplit(e.target.value)}>
                      {["dev", "calibration", "test", "stress", "dev2", "cal2", "eval2"].map((s) => (
                        <option key={s}>{s}</option>
                      ))}
                    </select>
                  </div>
                  <div style={{ flex: 1 }}>
                    <label>Sample</label>
                    <select value={sampleId} onChange={(e) => setSampleId(e.target.value)} style={{ width: "100%" }}>
                      {samples.map((s) => (
                        <option key={s.sample_id} value={s.sample_id}>
                          {s.sample_id} · {s.scenario_id} · expect {s.expected.outcome}
                        </option>
                      ))}
                    </select>
                  </div>
                </div>
                <div className="small muted">{sample?.request}</div>
                <div className="field" style={{ marginTop: 6 }}>
                  <label>
                    <input type="checkbox" checked={inject} onChange={(e) => setInject(e.target.checked)} /> inject the
                    sample's fault plan (labels go only to the isolated ground-truth store)
                  </label>
                </div>
              </>
            ) : (
              <div className="field">
                <label>Request</label>
                <textarea value={request} onChange={(e) => setRequest(e.target.value)} />
              </div>
            )}
          </div>
          <div className="col">
            <div className="field">
              <label>Model provider</label>
              <select value={provider} onChange={(e) => setProvider(e.target.value)}>
                {Object.entries(meta?.providers ?? { mock: true }).map(([k, ok]) => (
                  <option key={k} value={k} disabled={!ok}>
                    {k}
                    {k === "mock" ? " (deterministic, offline)" : ok ? " (real model)" : " (not configured)"}
                  </option>
                ))}
              </select>
            </div>
            <label>Extra faults</label>
            {faults.map((f, i) => (
              <div key={i} className="row small" style={{ marginBottom: 4 }}>
                <select value={f.fault_type} onChange={(e) => setFaults(faults.map((x, j) => (j === i ? { ...x, fault_type: e.target.value } : x)))}>
                  {FAULT_TYPES.map((t) => <option key={t}>{t}</option>)}
                </select>
                <select value={f.target_agent} onChange={(e) => setFaults(faults.map((x, j) => (j === i ? { ...x, target_agent: e.target.value, target: TARGETS[e.target.value][0] } : x)))}>
                  {Object.keys(TARGETS).map((t) => <option key={t}>{t}</option>)}
                </select>
                <select value={f.target} onChange={(e) => setFaults(faults.map((x, j) => (j === i ? { ...x, target: e.target.value } : x)))}>
                  {TARGETS[f.target_agent].map((t) => <option key={t}>{t}</option>)}
                </select>
                <label>
                  <input type="checkbox" checked={f.persistent} onChange={(e) => setFaults(faults.map((x, j) => (j === i ? { ...x, persistent: e.target.checked } : x)))} /> persistent
                </label>
                <a onClick={() => setFaults(faults.filter((_, j) => j !== i))}>remove</a>
              </div>
            ))}
            <button className="secondary" onClick={() => setFaults([...faults, { fault_type: "timeout", target_agent: "researcher", target: "search_hotels", persistent: false }])}>
              + add fault
            </button>
            <div style={{ marginTop: 12 }}>
              <button onClick={submit} disabled={busy}>
                {busy ? "Running…" : "Run"}
              </button>
            </div>
          </div>
        </div>
        <ErrorBox error={error} />
      </div>

      <div className="panel">
        <h3>
          Traces <span className="muted small">({total} stored, all from real runs)</span>
        </h3>
        <div className="row small" style={{ marginBottom: 8 }}>
          <select value={filter.status} onChange={(e) => setFilter({ ...filter, status: e.target.value })}>
            <option value="">all statuses</option>
            <option>completed</option>
            <option>failed</option>
            <option>cancelled</option>
          </select>
          <label>
            <input type="checkbox" checked={filter.showReplays} onChange={(e) => setFilter({ ...filter, showReplays: e.target.checked })} /> show replay traces
          </label>
          <button className="secondary" onClick={load}>refresh</button>
        </div>
        {traces.length === 0 ? (
          <div className="muted">No traces yet. Launch a run above.</div>
        ) : (
          <table>
            <thead>
              <tr>
                <th>trace</th><th>task</th><th>scenario</th><th>status</th><th>outcome</th><th>duration</th><th>provider / model</th><th>started (UTC)</th><th>replay</th>
              </tr>
            </thead>
            <tbody>
              {traces.map((t) => (
                <tr key={t.trace_id} className="click" onClick={() => go(`/trace/${t.trace_id}`)}>
                  <td><code>{short(t.trace_id)}</code></td>
                  <td className="small">{t.task_id}</td>
                  <td className="small">{t.scenario_id}</td>
                  <td><Chip v={t.status} /></td>
                  <td>{t.outcome}</td>
                  <td>{fmtMs(t.duration_ms)}</td>
                  <td className="small">{t.provider} / {t.model}</td>
                  <td className="small">{t.started_at}</td>
                  <td className="small">{t.replay_mode ? `${t.replay_mode} of ${short(t.replay_of)}` : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </>
  );
}
