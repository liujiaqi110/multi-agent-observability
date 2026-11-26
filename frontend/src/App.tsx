import { useEffect, useState } from "react";
import { api } from "./api";
import RunsPage from "./pages/RunsPage";
import TracePage from "./pages/TracePage";
import BenchmarksPage from "./pages/BenchmarksPage";
import StatsPage from "./pages/StatsPage";
import AuditPage from "./pages/AuditPage";
import AnnotatePage from "./pages/AnnotatePage";

function useHash(): string {
  const [h, setH] = useState(window.location.hash || "#/runs");
  useEffect(() => {
    const f = () => setH(window.location.hash || "#/runs");
    window.addEventListener("hashchange", f);
    return () => window.removeEventListener("hashchange", f);
  }, []);
  return h;
}

export const go = (path: string) => {
  window.location.hash = path;
};

export default function App() {
  const hash = useHash();
  const [health, setHealth] = useState<any>(null);
  useEffect(() => {
    api.health().then(setHealth).catch(() => setHealth({ status: "down" }));
  }, [hash]);
  const parts = hash.replace(/^#\//, "").split("/");
  const section = parts[0] || "runs";
  let page;
  if (section === "trace" && parts[1]) page = <TracePage traceId={parts[1]} />;
  else if (section === "benchmarks") page = <BenchmarksPage runId={parts[1]} />;
  else if (section === "stats") page = <StatsPage />;
  else if (section === "audit") page = <AuditPage />;
  else if (section === "annotate") page = <AnnotatePage />;
  else page = <RunsPage />;
  const nav = [
    ["runs", "Runs & Traces"],
    ["benchmarks", "Benchmarks & Gate"],
    ["stats", "Cost / Latency"],
    ["audit", "Data Audit"],
    ["annotate", "Blind Annotation"],
  ];
  return (
    <>
      <header className="top">
        <span className="brand">MAO · Multi-Agent Observability</span>
        <nav>
          {nav.map(([k, label]) => (
            <a key={k} className={section === k || (k === "runs" && section === "trace") ? "active" : ""} onClick={() => go(`/${k}`)}>
              {label}
            </a>
          ))}
        </nav>
        <span className="health">
          API: {health?.status ?? "…"} · traces: {health?.traces ?? "—"} · db: {health?.db ?? "—"}
          {health?.auth && (
            <>
              {" "}· token{" "}
              <input
                aria-label="API token"
                type="password"
                defaultValue={localStorage.getItem("mao_token") ?? ""}
                onChange={(e) => localStorage.setItem("mao_token", e.target.value)}
                style={{ width: 110, padding: "1px 4px" }}
              />
            </>
          )}
        </span>
      </header>
      <main>{page}</main>
    </>
  );
}
