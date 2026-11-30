"""Additional kind checks for rc.2 P4 (called by kind_verify.py on the same throw-away cluster):

  worker_scaling       the same backlog (40 x 2 s diagnostic items) drained by 2 and by 4 worker pods
  pod_kill_recovery    API pod force-killed (grace 0) under an in-cluster prober; worker pod force-killed while it
                       holds a 15 s item -> lease expiry, take-over, item succeeds (attempts 2)
  tenant_isolation     two tenants with their own operator tokens: B cannot read A's work items / traces, cannot
                       write into A's trace via OTLP; checked through the real Service, token auth, PostgreSQL RLS
  monitoring_alerting  Prometheus scrapes the API pods and loads deploy/monitoring/alert_rules.yml; Alertmanager
                       routes to an in-cluster webhook receiver. MaoDatabaseDown is triggered by refusing
                       connections (ALTER DATABASE ... ALLOW_CONNECTIONS false + terminating the app's backends --
                       non-destructive), then healed: firing, delivery, grouping/de-duplication, resolution.
Secrets/tokens stay in memory and inside the cluster; they are never written to the result file.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
NS = "mao"
REL = "mao"
MON = "monitoring"
PROM_IMAGE = "prom/prometheus:v3.4.1"
AM_IMAGE = "prom/alertmanager:v0.28.1"


PROBE_CASES = ("health", "ready", "metrics_anonymous", "metrics_with_metrics_reader", "traces_with_metrics_reader")
SCRAPE_NS_SET = r"networkPolicy.metricsFromNamespaceLabel.kubernetes\.io/metadata\.name=" + MON


def issue_metrics_token(k) -> str:
    """D-078: least-privilege scraper token (metrics:read only) issued with the platform CLI inside the API pod."""
    out = k.kubectl("exec", "-n", NS, f"deploy/{REL}-api", "--", "python", "-m", "agent_observability", "admin",
                    "issue-metrics-token", "--name", "prometheus", "--ttl-days", "1", timeout=120)
    return json.loads(out[out.index("{"):])["token"]


_PROBE_CODE = r'''
import os, urllib.request as u, urllib.error as e
def st(p, tok=None):
    r = u.Request("http://127.0.0.1:8000" + p, headers={"authorization": "Bearer " + tok} if tok else {})
    try:
        return u.urlopen(r, timeout=10).status
    except e.HTTPError as x:
        return x.code
t = os.environ["MT"]
print(st("/api/health"), st("/api/ready"), st("/metrics"), st("/metrics", t), st("/api/traces", t))
'''


def probe_status(k, token: str) -> tuple[list[str], list[str]]:
    got = k.kubectl("exec", "-n", NS, f"deploy/{REL}-api", "--", "env", f"MT={token}", "python", "-c", _PROBE_CODE,
                    timeout=60).split()
    return got[-5:], ["200", "200", "401", "200", "403"]


def psql(k, q: str, db: str = "mao") -> str:
    return k.kubectl("exec", "-n", NS, "deploy/pg", "--", "psql", "-U", "mao", "-d", db, "-tAc", q, check=False).strip()


def enqueue(k, n: int, seconds: float, tenant: str = "kindv") -> list[str]:
    code = ("from agent_observability.config import Settings\n"
            "from agent_observability.storage.store import Store\n"
            "from agent_observability.queue.store import QueueStore\n"
            "q=QueueStore(Store(Settings.from_env().db_url))\n"
            f"print(' '.join(q.enqueue('diag.sleep',{{'seconds':{seconds}}},tenant_key='{tenant}',actor='kindv')['id'] "
            f"for _ in range({n})))")
    out = k.kubectl("exec", "-n", NS, f"deploy/{REL}-worker", "--", "python", "-c", code, timeout=180)
    return out.strip().splitlines()[-1].split()


def wait_items(k, ids: list[str], timeout: float) -> tuple[float, dict]:
    t0 = time.time()
    idl = ",".join(f"'{i}'" for i in ids)
    st = {}
    while time.time() - t0 < timeout:
        rows = psql(k, f"SELECT status, count(*) FROM work_items WHERE id IN ({idl}) GROUP BY status")
        st = {r.split("|")[0]: int(r.split("|")[1]) for r in rows.splitlines() if "|" in r}
        if sum(v for s, v in st.items() if s in ("succeeded", "failed", "dead_letter", "cancelled")) == len(ids):
            break
        time.sleep(1)
    return time.time() - t0, st


def worker_scaling(k, record, wait_ready) -> None:
    res = {}
    for n in (2, 4):
        k.kubectl("scale", "-n", NS, f"deploy/{REL}-worker", f"--replicas={n}")
        k.kubectl("rollout", "status", "-n", NS, f"deploy/{REL}-worker", "--timeout=180s", check=False, timeout=200)
        wait_ready(k, "app.kubernetes.io/component=worker", 180)
        ids = enqueue(k, 40, 2.0)
        wall, st = wait_items(k, ids, 300)
        idl = ",".join(f"'{i}'" for i in ids)
        owners = psql(k, f"SELECT count(DISTINCT actor) FROM work_item_events WHERE item_id IN ({idl}) "
                         "AND to_status = 'running'")
        res[n] = {"items": 40, "item_seconds": 2.0, "wall_s": round(wall, 1), "status": st,
                  "distinct_workers": int(owners or 0)}
    ok = all(r["status"].get("succeeded") == 40 for r in res.values()) and res[4]["distinct_workers"] >= 4 \
        and res[4]["wall_s"] < res[2]["wall_s"] * 0.75
    record("worker_scaling", "PASS" if ok else "FAIL", runs=res,
           speedup=round(res[2]["wall_s"] / max(res[4]["wall_s"], 0.1), 2))
    k.kubectl("scale", "-n", NS, f"deploy/{REL}-worker", "--replicas=2")


def pod_kill_recovery(k, record, wait_ready, prober, prober_result, image: str) -> None:
    # API: force-kill one of two replicas while a prober polls through the Service
    prober(k, "ingress-nginx", "probe-kill", image, 60)
    time.sleep(5)
    api_pods = k.kubectl("get", "pods", "-n", NS, "-l", "app.kubernetes.io/component=api", "-o",
                         "jsonpath={.items[*].metadata.name}").split()
    t0 = time.time()
    k.kubectl("delete", "pod", "-n", NS, api_pods[0], "--grace-period=0", "--force", check=False)
    back = wait_ready(k, "app.kubernetes.io/component=api", 180)
    api_ready_s = round(time.time() - t0, 1)
    pr = prober_result(k, "ingress-nginx", "probe-kill", 180)
    # worker: force-kill the pod holding a 15 s item -> lease expiry (30 s) -> another worker takes over
    iid = enqueue(k, 1, 15.0)[0]
    holder = ""
    for _ in range(60):
        holder = psql(k, f"SELECT coalesce(lease_owner,'') || '|' || status FROM work_items WHERE id='{iid}'")
        if holder.endswith("|running"):
            break
        time.sleep(1)
    wpods = k.kubectl("get", "pods", "-n", NS, "-l", "app.kubernetes.io/component=worker", "-o",
                      "jsonpath={.items[*].metadata.name}").split()
    victim = next((p for p in wpods if p in holder), wpods[0])
    t1 = time.time()
    k.kubectl("delete", "pod", "-n", NS, victim, "--grace-period=0", "--force", check=False)
    wall, st = wait_items(k, [iid], 240)
    final = psql(k, f"SELECT status || '|' || attempts FROM work_items WHERE id='{iid}'")
    ok = back and pr and pr.get("ok") and final.startswith("succeeded")
    record("pod_kill_recovery", "PASS" if ok else "FAIL", api_killed=api_pods[0], api_ready_again_s=api_ready_s,
           prober_during_kill=pr, worker_killed=victim, item=iid, leased_by=holder.split("|")[0],
           item_final=final, item_recovered_after_s=round(time.time() - t1, 1),
           note="availability failures during a force kill are counted, not hidden")


def tenant_isolation(k, record) -> None:
    boot = k.kubectl("exec", "-n", NS, f"deploy/{REL}-api", "--", "python", "-m", "agent_observability", "admin",
                     "bootstrap", "--name", "kindv-admin", "--ttl-days", "1", timeout=120)
    admin = json.loads(boot[boot.index("{"):])["token"]
    code = r'''
import json, os, secrets, time, urllib.request as u
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
B = "http://127.0.0.1:8000"
def call(m, p, tok, body=None, ctype="application/json"):
    data = body if isinstance(body, bytes) else (json.dumps(body).encode() if body is not None else None)
    r = u.Request(B + p, data=data, method=m, headers={"authorization": "Bearer " + tok, "content-type": ctype})
    try:
        with u.urlopen(r, timeout=30) as x:
            return x.status, x.read(), dict(x.headers)
    except u.HTTPError as e:
        return e.code, e.read(), dict(e.headers)
A = os.environ["ADM"]
toks = {}
for t in ("ta", "tb"):
    call("POST", "/api/admin/tenants", A, {"id": t})
    sa = json.loads(call("POST", f"/api/tenants/{t}/principals", A, {"kind": "service_account", "display_name": t})[1])
    call("POST", f"/api/tenants/{t}/members", A, {"principal_id": sa["id"], "role": "operator"})
    toks[t] = json.loads(call("POST", f"/api/tenants/{t}/tokens", A, {"principal_id": sa["id"], "ttl_days": 1})[1])["token"]
def otlp(tid):
    req = ExportTraceServiceRequest(); ss = req.resource_spans.add().scope_spans.add(); now = time.time_ns()
    sp = ss.spans.add(); sp.trace_id = bytes.fromhex(tid); sp.span_id = secrets.token_bytes(8); sp.name = "s"
    sp.start_time_unix_nano, sp.end_time_unix_nano = now, now + 10
    return req.SerializeToString()
out = {}
s, b, _ = call("POST", "/api/v2/work", toks["ta"], {"kind": "run_task", "payload": {"request": "Plan a 2-day trip from Shanghai to Kyoto for 1 traveler with a total budget of 1500 USD.", "provider": "mock"}})
wid = json.loads(b).get("id"); out["a_enqueue"] = s
tid = secrets.token_hex(16)
s, _, h = call("POST", "/v1/traces", toks["ta"], otlp(tid), "application/x-protobuf"); out["a_otlp"] = (s, h.get("x-mao-ingested"))
out["a_reads_own_work"] = call("GET", f"/api/v2/work/{wid}", toks["ta"])[0]
out["a_reads_own_trace"] = call("GET", f"/api/traces/{tid}", toks["ta"])[0]
out["b_reads_a_work"] = call("GET", f"/api/v2/work/{wid}", toks["tb"])[0]
out["b_reads_a_trace"] = call("GET", f"/api/traces/{tid}", toks["tb"])[0]
s, b, _ = call("GET", "/api/traces?limit=200", toks["tb"])
out["b_list_contains_a_trace"] = tid in b.decode(errors="replace")
s, _, h = call("POST", "/v1/traces", toks["tb"], otlp(tid), "application/x-protobuf")
out["b_otlp_into_a_trace"] = (s, h.get("x-mao-ingested"), h.get("x-mao-rejected"))
out["b_cancel_a_work"] = call("POST", f"/api/v2/work/{wid}/cancel", toks["tb"])[0]
out["no_token"] = call("GET", "/api/traces", "")[0]
print(json.dumps(out))
'''
    res = k.kubectl("exec", "-n", NS, f"deploy/{REL}-api", "--", "env", f"ADM={admin}", "python", "-c", code,
                    timeout=180)
    r = json.loads(res.strip().splitlines()[-1])
    a_trace_spans = psql(k, "SELECT count(*) FROM spans s JOIN traces t USING (trace_id) WHERE t.tenant_id='ta'")
    ok = (r["a_reads_own_work"] == 200 and r["a_reads_own_trace"] == 200 and r["b_reads_a_work"] in (403, 404)
          and r["b_reads_a_trace"] in (403, 404) and not r["b_list_contains_a_trace"]
          and str(r["b_otlp_into_a_trace"][1]) == "0" and r["b_cancel_a_work"] in (403, 404)
          and r["no_token"] == 401)
    record("tenant_isolation", "PASS" if ok else "FAIL", results=r, tenant_a_spans_in_db=a_trace_spans,
           note="operator tokens of two tenants through the Service's pod, token auth + PostgreSQL RLS (app role)")


def _monitoring_manifests() -> str:
    rules = (ROOT / "deploy" / "monitoring" / "alert_rules.yml").read_text(encoding="utf-8")
    prom = {"global": {"scrape_interval": "10s", "evaluation_interval": "10s"},
            "rule_files": ["/etc/prometheus/alert_rules.yml"],
            "alerting": {"alertmanagers": [{"static_configs": [{"targets": ["alertmanager.monitoring.svc:9093"]}]}]},
            "scrape_configs": [{"job_name": "mao-api", "metrics_path": "/metrics",
                                "authorization": {"type": "Bearer", "credentials_file": "/etc/prom-token/token"},
                                "dns_sd_configs": [{"names": [f"{REL}-api-headless.{NS}.svc"], "type": "A",
                                                    "port": 8000, "refresh_interval": "15s"}]}]}
    am = {"route": {"receiver": "hook", "group_by": ["alertname"], "group_wait": "10s", "group_interval": "30s",
                    "repeat_interval": "2m"},
          "receivers": [{"name": "hook", "webhook_configs": [{"url": "http://hook.monitoring.svc:8080/",
                                                             "send_resolved": True}]}]}
    hook = ("import http.server, json, sys, time\n"
            "class H(http.server.BaseHTTPRequestHandler):\n"
            "    def do_POST(self):\n"
            "        b = self.rfile.read(int(self.headers.get('content-length', 0)))\n"
            "        d = json.loads(b)\n"
            "        print(json.dumps({'t': time.time(), 'status': d.get('status'), 'groupKey': d.get('groupKey'),"
            " 'alerts': [(a['labels'].get('alertname'), a['status'], a['labels'].get('instance')) for a in d['alerts']]}),"
            " flush=True)\n"
            "        self.send_response(200); self.end_headers()\n"
            "    def log_message(self, *a): pass\n"
            "http.server.HTTPServer(('0.0.0.0', 8080), H).serve_forever()\n")
    sec = {"runAsNonRoot": True, "runAsUser": 65534, "readOnlyRootFilesystem": True, "allowPrivilegeEscalation": False,
           "capabilities": {"drop": ["ALL"]}}

    def dep(name, image, args, port, vols, mounts, cmd=None):
        c = {"name": name, "image": image, "imagePullPolicy": "IfNotPresent", "args": args,
             "ports": [{"containerPort": port}], "volumeMounts": mounts, "securityContext": sec,
             "resources": {"requests": {"cpu": "50m", "memory": "64Mi"}, "limits": {"cpu": "500m", "memory": "512Mi"}}}
        if cmd:
            c["command"] = cmd
        return [{"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": name, "namespace": MON},
                 "spec": {"replicas": 1, "selector": {"matchLabels": {"app": name}},
                          "template": {"metadata": {"labels": {"app": name}},
                                       "spec": {"containers": [c], "volumes": vols}}}},
                {"apiVersion": "v1", "kind": "Service", "metadata": {"name": name, "namespace": MON},
                 "spec": {"selector": {"app": name}, "ports": [{"port": port}]}}]

    items = [{"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "prom", "namespace": MON},
              "data": {"prometheus.yml": json.dumps(prom), "alert_rules.yml": rules}},
             {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "am", "namespace": MON},
              "data": {"alertmanager.yml": json.dumps(am)}},
             {"apiVersion": "v1", "kind": "Service", "metadata": {"name": f"{REL}-api-headless", "namespace": NS},
              "spec": {"clusterIP": "None", "selector": {"app.kubernetes.io/instance": REL,
                                                         "app.kubernetes.io/component": "api"},
                       "ports": [{"port": 8000}]}}]
    tmp = [{"name": "data", "emptyDir": {}}]
    items += dep("prometheus", PROM_IMAGE, ["--config.file=/etc/prometheus/prometheus.yml", "--storage.tsdb.path=/data",
                                            "--web.enable-lifecycle"], 9090,
                 tmp + [{"name": "cfg", "configMap": {"name": "prom"}},
                        {"name": "tok", "secret": {"secretName": "prom-token"}}],
                 [{"name": "cfg", "mountPath": "/etc/prometheus"}, {"name": "data", "mountPath": "/data"},
                  {"name": "tok", "mountPath": "/etc/prom-token", "readOnly": True}])
    items += dep("alertmanager", AM_IMAGE, ["--config.file=/etc/am/alertmanager.yml", "--storage.path=/data"], 9093,
                 tmp + [{"name": "cfg", "configMap": {"name": "am"}}],
                 [{"name": "cfg", "mountPath": "/etc/am"}, {"name": "data", "mountPath": "/data"}])
    return json.dumps({"apiVersion": "v1", "kind": "List", "items": items}), hook


def _prom_query(k, path: str) -> dict:
    code = ("import urllib.request as u, sys\n"
            f"print(u.urlopen('http://prometheus.monitoring.svc:9090{path}', timeout=20).read().decode())")
    out = k.kubectl("exec", "-n", MON, "deploy/hook", "--", "python", "-c", code, check=False, timeout=60)
    try:
        return json.loads(out.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        return {"error": out[-300:]}


def _hook_events(k) -> list[dict]:
    out = k.kubectl("logs", "-n", MON, "deploy/hook", check=False)
    ev = []
    for ln in out.splitlines():
        try:
            ev.append(json.loads(ln))
        except json.JSONDecodeError:
            pass
    return ev


def _scrape_state(k, attempts: int) -> tuple[list, list]:
    act, ups = [], []
    for _ in range(attempts):
        targets = _prom_query(k, "/api/v1/targets?state=active")
        act = (targets.get("data") or {}).get("activeTargets") or []
        ups = (_prom_query(k, "/api/v1/query?query=mao_db_up").get("data") or {}).get("result", [])
        if len(act) >= 2 and all(t.get("health") == "up" for t in act):
            break
        time.sleep(10)
    return ([(t.get("scrapeUrl"), t.get("health"), (t.get("lastError") or "")[:160]) for t in act],
            [(s["metric"].get("instance"), s["value"][1]) for s in ups])


def monitoring_alerting(k, record, wait_ready, image: str, metrics_token: str, allow_scrape) -> None:
    k.kubectl("create", "namespace", MON, check=False)
    sec = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "prom-token", "namespace": MON},
           "stringData": {"token": metrics_token}}
    k.kubectl("apply", "-f", "-", inp=json.dumps(sec))  # stdin: the token never touches the disk
    manifests, hook_code = _monitoring_manifests()
    k.kubectl("apply", "-f", "-", inp=manifests)
    hook = {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "hook", "namespace": MON},
            "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "hook"}},
                     "template": {"metadata": {"labels": {"app": "hook"}}, "spec": {
                         "securityContext": {"runAsNonRoot": True, "runAsUser": 10001},
                         "containers": [{"name": "hook", "image": image, "imagePullPolicy": "IfNotPresent",
                                         "command": ["python", "-c", hook_code],
                                         "ports": [{"containerPort": 8080}]}]}}}}
    svc = {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "hook", "namespace": MON},
           "spec": {"selector": {"app": "hook"}, "ports": [{"port": 8080}]}}
    k.kubectl("apply", "-f", "-", inp=json.dumps({"apiVersion": "v1", "kind": "List", "items": [hook, svc]}))
    ready = all(k.kubectl("rollout", "status", "-n", MON, f"deploy/{d}", "--timeout=180s", check=False,
                          timeout=200).find("successfully") >= 0 for d in ("prometheus", "alertmanager", "hook"))
    # 1a. scraping with the chart's DEFAULT NetworkPolicy (only ingress-nginx may reach the API pods)
    t_default, up_default = _scrape_state(k, 9)
    default_ok = len(t_default) >= 2 and all(t[1] == "up" for t in t_default)
    record("prometheus_scrape_default_policy", "INFO", scrape_up=default_ok, targets=t_default,
           note="the chart's NetworkPolicy admits only the ingress namespace; a scraper elsewhere is blocked unless "
                "networkPolicy.metricsFromNamespaceLabel is set (D-079)")
    # 1b. opt-in allowance for the monitoring namespace, then both API pods must be UP targets with mao_ metrics
    if not default_ok:
        allow_scrape()
    # D-080: the scraper token is also checked without the database (hash in the app secret) -> restart the API
    h = hashlib.sha256(metrics_token.encode()).hexdigest()
    k.kubectl("patch", "secret", "mao-secrets", "-n", NS, "--type", "merge", "-p",
              json.dumps({"stringData": {"metrics-token-sha256": h}}))
    k.kubectl("rollout", "restart", "-n", NS, f"deploy/{REL}-api")
    k.kubectl("rollout", "status", "-n", NS, f"deploy/{REL}-api", "--timeout=180s", check=False, timeout=200)
    wait_ready(k, "app.kubernetes.io/component=api", 180)
    t_after, up_after = _scrape_state(k, 18)
    rules = _prom_query(k, "/api/v1/rules")
    n_rules = sum(len(g.get("rules", [])) for g in (rules.get("data") or {}).get("groups", []))
    scrape_ok = ready and len(t_after) >= 2 and all(t[1] == "up" for t in t_after) and n_rules == 10
    record("prometheus_scrape", "PASS" if scrape_ok else "FAIL", components_ready=ready, rules_loaded=n_rules,
           allowance_applied=not default_ok, targets=t_after, mao_db_up=up_after,
           auth="metrics_reader bearer token from a Secret (D-078)")
    if not scrape_ok:
        record("alerting", "NOT RUN", reason="scraping failed; alert firing cannot be evaluated")
        return
    # 2. trigger MaoDatabaseDown without destroying data: refuse new connections, terminate the app's sessions
    t0 = time.time()
    # r5: these must run from ANOTHER database -- once mao refuses connections, "psql -d mao" fails too (even for
    # the superuser), so the old code neither terminated the app's sessions nor ever re-enabled connections
    diag: dict = {"disable": psql(k, "ALTER DATABASE mao ALLOW_CONNECTIONS false", db="postgres")}
    diag["terminated_app_sessions"] = psql(k, "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
                                              "WHERE datname = 'mao' AND usename = 'mao_app'", db="postgres")
    fired_at = None
    for i in range(40):  # up to ~200 s
        if i == 12:  # ~60 s in: what does Prometheus see?
            diag["mao_db_up_at_60s"] = [(x["metric"].get("instance"), x["value"][1]) for x in
                                        (_prom_query(k, "/api/v1/query?query=mao_db_up").get("data") or {})
                                        .get("result", [])]
        if i == 20:
            diag["alerts_at_100s"] = [(x["metric"].get("alertname"), x["metric"].get("alertstate")) for x in
                                      (_prom_query(k, "/api/v1/query?query=ALERTS").get("data") or {})
                                      .get("result", [])]
        ev = _hook_events(k)
        if any(e["status"] == "firing" and any(a[0] == "MaoDatabaseDown" for a in e["alerts"]) for e in ev):
            fired_at = time.time()
            break
        time.sleep(5)
    if fired_at:  # keep the condition for > repeat_interval to observe de-duplication / grouping
        time.sleep(max(0, 170 - (time.time() - fired_at)))
    down_s = time.time() - t0
    ev_firing = [e for e in _hook_events(k) if e["status"] == "firing"]
    # 3. heal and wait for the resolved notification
    diag["enable"] = psql(k, "ALTER DATABASE mao ALLOW_CONNECTIONS true", db="postgres")
    t1 = time.time()
    resolved_at = None
    for _ in range(36):
        ev = _hook_events(k)
        if any(e["status"] == "resolved" and any(a[0] == "MaoDatabaseDown" for a in e["alerts"]) for e in ev):
            resolved_at = time.time()
            break
        time.sleep(5)
    api_ok = wait_ready(k, "app.kubernetes.io/component=api", 120)
    ev = _hook_events(k)
    dbdown = [e for e in ev_firing if any(a[0] == "MaoDatabaseDown" for a in e["alerts"])]
    alerts_per_notification = [len(e["alerts"]) for e in dbdown]
    scrape_alert = [e for e in ev if any(a[0] == "MaoApiScrapeFailing" for a in e["alerts"])]
    ok = bool(fired_at and resolved_at) and len(dbdown) <= 3 and api_ok and not scrape_alert
    record("alerting", "PASS" if ok else "FAIL", diagnostics=diag, scrape_failing_alerts_during_db_outage=len(scrape_alert),
           fired_after_s=round(fired_at - t0, 1) if fired_at else None, condition_held_s=round(down_s, 1),
           firing_notifications=len(dbdown), alerts_per_notification=alerts_per_notification,
           resolved_after_heal_s=round(resolved_at - t1, 1) if resolved_at else None,
           api_ready_after_heal=api_ok, receiver_events=ev[-8:],
           dedup_note="rule for=1m, scrape/eval 10 s, group_by alertname, group_interval 30 s, repeat 2 m: one "
                      "grouped notification per repeat interval (both API pods' series in one), not one per evaluation")
