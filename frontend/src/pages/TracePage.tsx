import { useCallback, useEffect, useMemo, useState } from "react";
import { ReactFlow, Background, Controls, MarkerType, type Edge, type Node } from "@xyflow/react";
import { api, fmtMs, short, Json } from "../api";
import { go } from "../App";
import { Chart, Chip, ErrorBox, JsonView } from "./common";

const AGENT_POS: Record<string, [number, number]> = {
  supervisor: [380, 0],
  researcher: [0, 170],
  budget: [250, 170],
  planner: [500, 170],
  reviewer: [750, 170],
  orchestrator: [380, -120],
};
const KIND_COLOR: Record<string, string> = {
  run: "#64748b", agent: "#2f6fdb", tool: "#0f9d8a", llm: "#8b5cf6", "message.send": "#f59e0b", "message.receive": "#eab308", internal: "#94a3b8",
};

export default function TracePage({ traceId }: { traceId: string }) {
  const [data, setData] = useState<Json | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState("topology");
  const [selected, setSelected] = useState<string | null>(null);
  const reload = useCallback(() => {
    api.trace(traceId).then(setData).catch((e) => setError(e.message));
  }, [traceId]);
  useEffect(reload, [reload]);
  if (error) return <ErrorBox error={error} />;
  if (!data) return <div className="muted">loading…</div>;
  const t = data.trace;
  const spans: Json[] = data.spans;
  const selectSpan = (id: string) => {
    setSelected(id);
    setTab("spans");
  };
  return (
    <>
      <div className="panel">
        <div className="row" style={{ alignItems: "center" }}>
          <h3 style={{ margin: 0 }}>Trace <code>{t.trace_id}</code></h3>
          <Chip v={t.status} />
          <span className="chip">outcome: {t.outcome ?? "—"}</span>
          <span className="chip">{fmtMs(t.duration_ms)}</span>
          <span className="chip">{t.provider} / {t.model}</span>
          {t.replay_of && (
            <span className="chip warn">
              {t.replay_mode} of <a onClick={() => go(`/trace/${t.replay_of}`)}>{short(t.replay_of)}</a>
            </span>
          )}
          <span className={`chip ${data.validation.valid ? "ok" : "err"}`}>
            integrity: {data.validation.valid ? "valid" : `${data.validation.problems.length} problems`}
          </span>
        </div>
        <div className="kv small" style={{ marginTop: 8 }}>
          <div>task</div><div>{t.task_id} · scenario {t.scenario_id} · seed {t.seed ?? "—"} · config {t.config_version}</div>
          <div>request</div><div>{t.input?.request}</div>
          <div>result</div><div>{t.output?.reason ?? ""} {t.output?.missing_fields?.length ? `missing: ${t.output.missing_fields.join(", ")}` : ""}</div>
          <div>counts</div><div>{spans.length} spans · {data.events.length} events · {data.messages.length} messages · {data.checkpoints.length} checkpoints</div>
        </div>
        {!data.validation.valid && <JsonView value={data.validation.problems} />}
      </div>
      <div className="panel">
        <div className="tabs">
          {["topology", "timeline", "spans", "evaluation", "attribution", "replay"].map((k) => (
            <button key={k} className={tab === k ? "active" : ""} onClick={() => setTab(k)}>{k}</button>
          ))}
        </div>
        {tab === "topology" && <Topology traceId={traceId} />}
        {tab === "timeline" && <Timeline trace={t} spans={spans} onSelect={selectSpan} />}
        {tab === "spans" && <Spans data={data} selected={selected} setSelected={setSelected} />}
        {tab === "evaluation" && <Evaluation traceId={traceId} />}
        {tab === "attribution" && <Attribution traceId={traceId} spans={spans} onSelect={selectSpan} />}
        {tab === "replay" && <Replay traceId={traceId} checkpoints={data.checkpoints} />}
      </div>
    </>
  );
}

function Topology({ traceId }: { traceId: string }) {
  const [topo, setTopo] = useState<Json | null>(null);
  useEffect(() => {
    api.topology(traceId).then(setTopo);
  }, [traceId]);
  const { nodes, edges } = useMemo(() => {
    if (!topo) return { nodes: [] as Node[], edges: [] as Edge[] };
    const nodes: Node[] = [];
    const edges: Edge[] = [];
    for (const a of topo.agents) {
      const [x, y] = AGENT_POS[a.id] ?? [380, 400];
      nodes.push({
        id: a.id, position: { x, y },
        data: { label: `${a.id}${a.errors ? ` ⚠ ${a.errors}` : ""}\n${a.spans} span(s)` },
        style: { border: `2px solid ${a.errors ? "#d64545" : "#2f6fdb"}`, borderRadius: 8, padding: 8, width: 150, whiteSpace: "pre-line", fontWeight: 600 },
      });
    }
    const perAgent: Record<string, number> = {};
    for (const tl of topo.tools) {
      const [ax, ay] = AGENT_POS[tl.agent] ?? [380, 400];
      const i = (perAgent[tl.agent] = (perAgent[tl.agent] ?? 0) + 1) - 1;
      const y = tl.agent === "supervisor" ? ay - 0 : ay + 140 + i * 56;
      const x = tl.agent === "supervisor" ? ax + 200 + i * 0 : ax;
      const yy = tl.agent === "supervisor" ? y + i * 56 - 40 : y;
      nodes.push({
        id: tl.id, position: { x, y: yy },
        data: { label: `${tl.type === "llm" ? "🧠" : "🔧"} ${tl.operation} ×${tl.calls}${tl.errors ? ` (${tl.errors} err)` : ""}` },
        style: { fontSize: 11, width: 170, padding: 4, borderRadius: 6, border: `1px solid ${tl.errors ? "#d64545" : "#cbd5e1"}`, background: tl.type === "llm" ? "#f5f0ff" : "#effaf8" },
      });
      edges.push({ id: `${tl.agent}->${tl.id}`, source: tl.agent, target: tl.id, style: { stroke: "#cbd5e1" } });
    }
    for (const e of topo.message_edges) {
      edges.push({
        id: `m:${e.source}->${e.target}`, source: e.source, target: e.target, animated: true,
        label: `${e.message_types.join(", ")} ×${e.count}${e.undelivered ? ` (${e.undelivered} undelivered)` : ""}`,
        markerEnd: { type: MarkerType.ArrowClosed }, style: { stroke: "#f59e0b", strokeWidth: 2 },
        labelStyle: { fontSize: 11 },
      });
    }
    return { nodes, edges };
  }, [topo]);
  if (!topo) return <div className="muted">loading…</div>;
  return (
    <>
      <div className="note">{topo.note} Orange edges = agent messages (send→receive span links); grey = tool / model calls.</div>
      <div className="flow">
        <ReactFlow nodes={nodes} edges={edges} fitView>
          <Background />
          <Controls />
        </ReactFlow>
      </div>
    </>
  );
}

function Timeline({ trace, spans, onSelect }: { trace: Json; spans: Json[]; onSelect: (id: string) => void }) {
  const option = useMemo(() => {
    const ordered = [...spans].sort((a, b) => a.start_ns - b.start_ns);
    const cats = ordered.map((s) => `${s.agent_id ?? ""} · ${s.operation}`);
    const t0 = trace.start_ns;
    const data = ordered.map((s, i) => ({
      value: [i, (s.start_ns - t0) / 1e6, ((s.end_ns ?? s.start_ns) - t0) / 1e6, s.duration_ms],
      itemStyle: { color: s.status === "error" ? "#d64545" : KIND_COLOR[s.span_kind] ?? "#94a3b8" },
      span_id: s.span_id, name: s.name, status: s.status, kind: s.span_kind,
    }));
    return {
      tooltip: {
        formatter: (p: any) =>
          `${p.data.name}<br/>${p.data.kind} · ${p.data.status}<br/>start ${p.value[1].toFixed(2)} ms · dur ${Number(p.value[3]).toFixed(2)} ms (monotonic)`,
      },
      grid: { left: 230, right: 30, top: 10, bottom: 40 },
      xAxis: { type: "value", name: "ms since trace start (wall clock)", nameLocation: "middle", nameGap: 26 },
      yAxis: { type: "category", data: cats, inverse: true, axisLabel: { fontSize: 10 } },
      dataZoom: [{ type: "inside", yAxisIndex: 0 }, { type: "slider", yAxisIndex: 0, right: 0, width: 12 }],
      series: [{
        type: "custom",
        renderItem: (_: any, api: any) => {
          const y = api.value(0);
          const s = api.coord([api.value(1), y]);
          const e = api.coord([api.value(2), y]);
          const h = api.size([0, 1])[1] * 0.6;
          return { type: "rect", shape: { x: s[0], y: s[1] - h / 2, width: Math.max(e[0] - s[0], 2), height: h }, style: api.style() };
        },
        encode: { x: [1, 2], y: 0 },
        data,
      }],
    };
  }, [trace, spans]);
  const onClick = useCallback((p: any) => onSelect(p.data.span_id), [onSelect]);
  return (
    <>
      <div className="small muted">Click a bar to open the span. Colours: agent / tool / llm / message send / receive; red = error.</div>
      <Chart option={option} height={Math.max(360, spans.length * 18)} onClick={onClick} />
    </>
  );
}

function Spans({ data, selected, setSelected }: { data: Json; selected: string | null; setSelected: (s: string) => void }) {
  const spans: Json[] = data.spans;
  const children = useMemo(() => {
    const m: Record<string, Json[]> = {};
    for (const s of spans) (m[s.parent_span_id ?? "root"] ||= []).push(s);
    Object.values(m).forEach((l) => l.sort((a, b) => a.start_ns - b.start_ns));
    return m;
  }, [spans]);
  const sel = spans.find((s) => s.span_id === selected) ?? spans[0];
  const events = data.events.filter((e: Json) => e.span_id === sel?.span_id);
  const render = (s: Json, depth: number): any => (
    <div key={s.span_id}>
      <div className={`node ${sel?.span_id === s.span_id ? "sel" : ""}`} style={{ paddingLeft: depth * 14 }} onClick={() => setSelected(s.span_id)}>
        <span style={{ color: KIND_COLOR[s.span_kind] }}>■</span> {s.name}{" "}
        {s.status === "error" && <Chip v="error" label={s.error_type} />} <span className="muted small">{fmtMs(s.duration_ms)}</span>
      </div>
      {(children[s.span_id] ?? []).map((c) => render(c, depth + 1))}
    </div>
  );
  return (
    <div className="row">
      <div className="col span-tree" style={{ maxWidth: 520 }}>
        {(children["root"] ?? []).map((s) => render(s, 0))}
      </div>
      <div className="col">
        {sel && (
          <>
            <div className="kv">
              <div>span</div><div><code>{sel.span_id}</code> parent <code>{sel.parent_span_id ?? "—"}</code></div>
              <div>agent / op</div><div>{sel.agent_id} · {sel.operation} · {sel.span_kind}</div>
              <div>call key</div><div>{sel.call_key ?? "—"}</div>
              <div>status</div><div><Chip v={sel.status} /> {sel.error_type} {sel.error_message}</div>
              <div>time (UTC)</div><div>{sel.started_at} → {sel.ended_at} ({fmtMs(sel.duration_ms)} monotonic)</div>
              <div>model</div><div>{sel.model ?? "—"} · tokens in {sel.input_tokens ?? "null"} / out {sel.output_tokens ?? "null"} · cost {sel.cost ?? "null"}</div>
              <div>depends on</div><div>{(sel.depends_on ?? []).map((d: string) => <a key={d} onClick={() => setSelected(d)}> {short(d)}</a>)}</div>
              <div>links</div><div>{(sel.links ?? []).map((l: Json) => <a key={l.span_id} onClick={() => setSelected(l.span_id)}> {short(l.span_id)} ({l.attributes?.relation})</a>)}</div>
            </div>
            <h4>Events</h4>
            <table>
              <thead><tr><th>#</th><th>type</th><th>attributes</th></tr></thead>
              <tbody>
                {events.map((e: Json) => (
                  <tr key={e.event_id}><td>{e.sequence}</td><td>{e.event_type}</td><td className="small"><code>{JSON.stringify(e.attributes)}</code></td></tr>
                ))}
              </tbody>
            </table>
            <h4>Input</h4>
            <JsonView value={sel.input} />
            <h4>Output</h4>
            <JsonView value={sel.output} />
          </>
        )}
      </div>
    </div>
  );
}

function Evaluation({ traceId }: { traceId: string }) {
  const [ev, setEv] = useState<Json | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [judge, setJudge] = useState(false);
  const [judgeProvider, setJudgeProvider] = useState("mock");
  const [ann, setAnn] = useState({ metric: "task_success", label: "pass", annotator: "", note: "" });
  const load = () => api.evaluations(traceId).then(setEv);
  useEffect(() => {
    load();
  }, [traceId]);
  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.evaluate(traceId, { judge, judge_provider: judgeProvider });
      await load();
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  const save = async () => {
    try {
      await api.annotate(traceId, ann);
      await load();
    } catch (e: any) {
      setError(e.message);
    }
  };
  const rows: Json[] = ev?.results ?? [];
  const table = (cat: string) => (
    <table>
      <thead><tr><th>metric</th><th>verdict</th><th>score</th><th>evaluator</th><th>evidence</th></tr></thead>
      <tbody>
        {rows.filter((r) => r.category === cat).map((r) => (
          <tr key={r.id}>
            <td>{r.metric}</td><td><Chip v={r.verdict} /></td><td>{r.score ?? "—"}</td>
            <td className="small">{r.evaluator}@{r.evaluator_version}</td>
            <td className="small"><code>{JSON.stringify(r.judge ? { ...r.evidence, judge_model: r.judge.model, parse_status: r.judge.parse_status, self_eval: r.judge.self_evaluation } : r.evidence)}</code></td>
          </tr>
        ))}
      </tbody>
    </table>
  );
  return (
    <>
      <div className="row" style={{ alignItems: "center" }}>
        <button onClick={run} disabled={busy}>{busy ? "Evaluating…" : "Run evaluation"}</button>
        <label><input type="checkbox" checked={judge} onChange={(e) => setJudge(e.target.checked)} /> include LLM judge</label>
        <select value={judgeProvider} onChange={(e) => setJudgeProvider(e.target.value)} disabled={!judge}>
          <option>mock</option><option>deepseek</option><option>ollama</option>
        </select>
        <span className="small muted">run: {ev?.evaluation_run_id ?? "none yet"}</span>
      </div>
      <ErrorBox error={error} />
      <div className="note">All automatic scores are <b>evaluation_status=provisional, human_approved=false</b>. Outcome and trajectory are scored separately.</div>
      {rows.length > 0 && (
        <div className="row">
          <div className="col"><h4>Outcome</h4>{table("outcome")}</div>
          <div className="col"><h4>Trajectory</h4>{table("trajectory")}</div>
        </div>
      )}
      <h4>Human annotation (independent label for judge calibration)</h4>
      <div className="row small">
        <input placeholder="metric" value={ann.metric} onChange={(e) => setAnn({ ...ann, metric: e.target.value })} />
        <select value={ann.label} onChange={(e) => setAnn({ ...ann, label: e.target.value })}><option>pass</option><option>fail</option></select>
        <input placeholder="annotator name" value={ann.annotator} onChange={(e) => setAnn({ ...ann, annotator: e.target.value })} />
        <input placeholder="note" value={ann.note} onChange={(e) => setAnn({ ...ann, note: e.target.value })} style={{ flex: 1 }} />
        <button className="secondary" onClick={save} disabled={!ann.annotator}>save label</button>
      </div>
      <table style={{ marginTop: 8 }}>
        <thead><tr><th>metric</th><th>label</th><th>annotator</th><th>note</th><th>at</th></tr></thead>
        <tbody>{(ev?.annotations ?? []).map((a: Json) => <tr key={a.id}><td>{a.metric}</td><td><Chip v={a.label} /></td><td>{a.annotator}</td><td>{a.note}</td><td className="small">{a.created_at}</td></tr>)}</tbody>
      </table>
    </>
  );
}

function Attribution({ traceId, spans, onSelect }: { traceId: string; spans: Json[]; onSelect: (id: string) => void }) {
  const [results, setResults] = useState<Record<string, Json>>({});
  const [gt, setGt] = useState<Json[] | null>(null);
  const [cf, setCf] = useState<Record<string, Json>>({});
  const [error, setError] = useState<string | null>(null);
  const byId = useMemo(() => Object.fromEntries(spans.map((s) => [s.span_id, s])), [spans]);
  const runAll = async () => {
    setError(null);
    try {
      const out: Record<string, Json> = {};
      for (const m of ["graph", "earliest_error", "last_error"]) out[m] = await api.attribute(traceId, m);
      setResults(out);
    } catch (e: any) {
      setError(e.message);
    }
  };
  useEffect(() => {
    api.attributions(traceId).then((rows) => {
      const out: Record<string, Json> = {};
      for (const r of rows) out[r.method] = r;
      setResults(out);
    });
  }, [traceId]);
  const injected = new Set((gt ?? []).flatMap((g) => g.injected_span_ids));
  const verify = async (sid: string) => {
    try {
      const r = await api.counterfactual(traceId, sid);
      setCf({ ...cf, [sid]: r });
    } catch (e: any) {
      setError(e.message);
    }
  };
  return (
    <>
      <div className="row" style={{ alignItems: "center" }}>
        <button onClick={runAll}>Run attribution (graph + baselines)</button>
        <button className="secondary" onClick={() => api.groundTruth(traceId).then((r) => setGt(r.faults)).catch((e) => setError(`Ground truth not available: ${e.message}`))}>Reveal injected ground truth</button>
      </div>
      <ErrorBox error={error} />
      <div className="note">Methods read only spans / events / messages. Ground truth comes from a separate store and is shown here for human comparison only.</div>
      {gt && (
        <div className="panel">
          <h4 style={{ marginTop: 0 }}>Ground truth ({gt.length} fault(s))</h4>
          {gt.length === 0 && <div className="muted">No faults were injected into this trace.</div>}
          {gt.map((g) => (
            <div key={g.fault_id} className="small">
              <b>{g.fault_type}</b> on {g.target_agent}/{g.target_operation} → spans {g.injected_span_ids.length ? g.injected_span_ids.map((s: string) => <a key={s} onClick={() => onSelect(s)}> {short(s)}</a>) : "(not triggered)"}
            </div>
          ))}
        </div>
      )}
      <div className="row">
        {Object.entries(results).map(([m, r]) => (
          <div className="col" key={m}>
            <h4>{m} <Chip v={r.verdict} /></h4>
            <table>
              <thead><tr><th>#</th><th>span</th><th>score</th><th>signals</th><th></th></tr></thead>
              <tbody>
                {(r.candidates ?? []).slice(0, 8).map((c: Json, i: number) => (
                  <tr key={c.span_id} className={injected.has(c.span_id) ? "hit" : ""}>
                    <td>{i + 1}</td>
                    <td><a onClick={() => onSelect(c.span_id)}>{byId[c.span_id]?.agent_id}/{byId[c.span_id]?.operation}</a>{c.propagated && <span className="chip warn">propagated</span>}</td>
                    <td>{c.score}</td>
                    <td className="small">{(c.signals ?? []).join(", ")}</td>
                    <td>
                      {m === "graph" && i < 3 && (
                        cf[c.span_id] ? (
                          <span className="small">{cf[c.span_id].applicable === false ? "n/a" : cf[c.span_id].symptoms_resolved ? "✔ resolves" : cf[c.span_id].symptoms_improved ? "◐ improves" : "✘ no effect"}</span>
                        ) : <a className="small" onClick={() => verify(c.span_id)}>counterfactual</a>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ))}
      </div>
      {Object.keys(cf).length > 0 && <div className="note">Counterfactual = real re-execution of the intervened call (and any call whose input changed); other calls served from the recording.</div>}
    </>
  );
}

function Replay({ traceId, checkpoints }: { traceId: string; checkpoints: Json[] }) {
  const [ev, setEv] = useState<Json | null>(null);
  const [step, setStep] = useState(1);
  const [results, setResults] = useState<Json[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [cp, setCp] = useState("");
  useEffect(() => {
    api.eventReplay(traceId).then((r) => {
      setEv(r);
      setStep(1);
    });
    api.replays(traceId).then((r) => setResults(r.map((x) => x.result)));
  }, [traceId]);
  const go2 = async (body: Json) => {
    setBusy(true);
    setError(null);
    try {
      const r = await api.replay(traceId, body);
      setResults([...results, r]);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  const steps: Json[] = ev?.steps ?? [];
  const cur = steps[step - 1];
  const resumable = checkpoints.filter((c) => c.stage === "parse" || c.stage === "research");
  return (
    <>
      <h4>1 · Read-only event replay <span className="muted small">(executes nothing)</span></h4>
      {steps.length > 0 && (
        <>
          <div className="stepper">
            <button className="secondary" onClick={() => setStep(Math.max(1, step - 1))}>◀</button>
            <input type="range" min={1} max={steps.length} value={step} onChange={(e) => setStep(+e.target.value)} />
            <button className="secondary" onClick={() => setStep(Math.min(steps.length, step + 1))}>▶</button>
            <span className="small">step {step}/{steps.length} · t={cur?.t_ms} ms</span>
          </div>
          <table className="small" style={{ marginTop: 6 }}>
            <tbody>
              {steps.slice(Math.max(0, step - 6), step).map((s) => (
                <tr key={s.step} style={{ fontWeight: s.step === step ? 700 : 400 }}>
                  <td>{s.step}</td><td>{s.t_ms} ms</td><td>{s.kind}</td><td>{s.agent_id}</td><td>{s.operation ?? s.event_type}</td>
                  <td>{s.status && <Chip v={s.status} />}</td><td><code>{s.attributes ? JSON.stringify(s.attributes).slice(0, 140) : ""}</code></td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
      <h4>2 · Recorded-output replay <span className="muted small">(re-runs agent logic; every tool/model/message output served from the recording; no live calls, no side effects)</span></h4>
      <button onClick={() => go2({ mode: "recorded" })} disabled={busy}>Run recorded replay</button>
      <h4>3 · Real re-execution <span className="muted small">(live tools + model, faults not injected; side effects protected by idempotency keys)</span></h4>
      <div className="row" style={{ alignItems: "center" }}>
        <select value={cp} onChange={(e) => setCp(e.target.value)}>
          <option value="">from the start</option>
          {resumable.map((c) => <option key={c.checkpoint_id} value={c.checkpoint_id}>from checkpoint {c.stage} (iteration {c.iteration})</option>)}
        </select>
        <button onClick={() => go2({ mode: "reexecute", checkpoint_id: cp || null, provider: "mock" })} disabled={busy}>Re-execute (mock model)</button>
      </div>
      <ErrorBox error={error} />
      {results.length > 0 && (
        <table style={{ marginTop: 10 }}>
          <thead><tr><th>mode</th><th>new trace</th><th>source → replay outcome</th><th>outputs equal</th><th>side effects</th><th>details</th></tr></thead>
          <tbody>
            {results.map((r, i) => (
              <tr key={i}>
                <td>{r.mode}{r.from_checkpoint ? " (checkpoint)" : ""}</td>
                <td><a onClick={() => go(`/trace/${r.new_trace_id}`)}>{short(r.new_trace_id)}</a></td>
                <td>{r.source_outcome ?? r.before?.outcome} → {r.replay_outcome ?? r.after?.outcome}</td>
                <td>{r.outputs_equal == null ? "—" : r.outputs_equal ? "yes" : "no"}</td>
                <td>{r.external_side_effects ?? r.new_side_effects ?? "—"}{r.hold_deduplicated ? " (hold deduplicated)" : ""}</td>
                <td className="small"><code>{JSON.stringify({ unconsumed: r.unconsumed_recorded_calls, divergence: r.divergence, symptoms: r.replay_symptoms ?? r.after })}</code></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  );
}
