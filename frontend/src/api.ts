// Thin typed client for the platform API. All data shown in the UI comes from these calls.

export type Json = Record<string, any>;

async function req<T = any>(path: string, init?: RequestInit): Promise<T> {
  const token = localStorage.getItem("mao_token");
  const r = await fetch(path, {
    ...init,
    headers: {
      "content-type": "application/json",
      ...(token ? { authorization: `Bearer ${token}` } : {}),
      ...(init?.headers || {}),
    },
  });
  const text = await r.text();
  const body = text ? JSON.parse(text) : null;
  if (!r.ok) throw new Error(body?.detail ? JSON.stringify(body.detail) : `${r.status} ${r.statusText}`);
  return body as T;
}

export const api = {
  meta: () => req("/api/meta"),
  health: () => req("/api/health"),
  samples: (split: string) => req<Json[]>(`/api/datasets/${split}/samples`),
  traces: (q: Record<string, string | number | boolean> = {}) =>
    req<{ total: number; items: Json[] }>(`/api/traces?${new URLSearchParams(q as any)}`),
  trace: (id: string) => req(`/api/traces/${id}`),
  topology: (id: string) => req(`/api/traces/${id}/topology`),
  run: (body: Json) => req("/api/runs", { method: "POST", body: JSON.stringify(body) }),
  evaluate: (id: string, body: Json) => req(`/api/traces/${id}/evaluate`, { method: "POST", body: JSON.stringify(body) }),
  evaluations: (id: string) => req(`/api/traces/${id}/evaluations`),
  annotate: (id: string, body: Json) =>
    req(`/api/traces/${id}/annotations`, { method: "POST", body: JSON.stringify(body) }),
  calibration: (metric: string) => req(`/api/calibration/${metric}`),
  attribute: (id: string, method: string) =>
    req(`/api/traces/${id}/attribute`, { method: "POST", body: JSON.stringify({ method }) }),
  attributions: (id: string) => req<Json[]>(`/api/traces/${id}/attributions`),
  groundTruth: (id: string) => req(`/api/traces/${id}/ground-truth`),
  annotationQueue: (annotator: string) => req(`/api/annotation/queue?${new URLSearchParams({ annotator })}`),
  annotationItem: (item: string) => req(`/api/annotation/items/${item}`),
  annotationLabel: (item: string, body: Json) =>
    req(`/api/annotation/items/${item}/labels`, { method: "POST", body: JSON.stringify(body) }),
  eventReplay: (id: string) => req(`/api/traces/${id}/replay/events`),
  replay: (id: string, body: Json) => req(`/api/traces/${id}/replay`, { method: "POST", body: JSON.stringify(body) }),
  replays: (id: string) => req<Json[]>(`/api/traces/${id}/replays`),
  counterfactual: (id: string, span_id: string) =>
    req(`/api/traces/${id}/counterfactual`, { method: "POST", body: JSON.stringify({ span_id }) }),
  stats: (q: Record<string, string> = {}) => req(`/api/stats?${new URLSearchParams(q)}`),
  benchmarks: () => req("/api/benchmarks"),
  benchmark: (id: string) => req(`/api/benchmarks/${id}`),
  startBenchmark: (body: Json) => req("/api/benchmarks", { method: "POST", body: JSON.stringify(body) }),
  job: (id: string) => req(`/api/jobs/${id}`),
  gate: (baseline: string, candidate: string) =>
    req(`/api/gate?${new URLSearchParams({ baseline, candidate })}`),
  audit: () => req("/api/audit"),
};

export const fmtMs = (v: number | null | undefined) =>
  v == null ? "—" : v >= 1000 ? `${(v / 1000).toFixed(2)} s` : `${v.toFixed(1)} ms`;
export const fmtPct = (v: number | null | undefined) => (v == null ? "—" : `${(v * 100).toFixed(1)}%`);
export const short = (id?: string | null, n = 8) => (id ? id.slice(0, n) : "—");
