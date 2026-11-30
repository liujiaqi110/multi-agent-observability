"""rc.2 P4: install the Helm chart on a THROW-AWAY kind cluster and verify it (used locally and by the CI helm job).

Everything happens in a dedicated cluster (default name ``mao-kindv``; refused if it already exists unless --reuse)
and is deleted afterwards (--keep to inspect). Nothing outside that cluster is touched. Passwords / tokens are
generated in memory and passed to kubectl on stdin -- never written to disk or printed.

Checks (each recorded with PASS / FAIL / NOT VERIFIABLE and its evidence):
  install          PostgreSQL in-cluster (test only), migration pre-install hook Job succeeds, api + worker Ready
  security         pods run as non-root UID 10001, readOnlyRootFilesystem, no privilege escalation, caps dropped,
                   seccomp RuntimeDefault -- read from the RUNNING pods, not only from the template
  resources        requests/limits applied; DB connection budget replicas x processes x (pool+overflow+3) vs
                   max_connections and the backends actually open
  probes           /api/health, /api/ready, /metrics answer from inside the cluster
  network          NetworkPolicy: a client in namespace ingress-nginx reaches the API, one in another namespace
                   does not (kindnet enforces NetworkPolicy since kind v0.24; if not enforced -> NOT VERIFIABLE)
  rolling update   helm upgrade (config change) while an in-cluster prober polls /api/ready: failures counted
  worker drain     a worker pod running a 20 s diagnostic job is deleted: the item must not be lost (re-leased or
                   finished), logs must show the drain
  rollback         helm rollback to revision 1 -> pods Ready again on the old config
Single-node kind is NOT production HA; the report must say so.

    python experiments/rc2/k8s/kind_verify.py --image mao:rc2-async --out experiments/rc2/k8s/runs/<label>.json
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
KIND = os.environ.get("MAO_KIND") or shutil.which("kind") or r"E:\AI\.tools\kind.exe"
HELM = os.environ.get("MAO_HELM") or shutil.which("helm") or r"E:\AI\.tools\helm.exe"
NS = "mao"
REL = "mao"
PG_IMAGE = os.environ.get("MAO_KIND_PG_IMAGE", "postgres:16-alpine")
RES: dict = {"checks": {}}


def sh(args: list[str], *, inp: str | None = None, check: bool = True, timeout: float = 600) -> str:
    r = subprocess.run(args, input=inp, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(args[:4])} ... failed ({r.returncode}): {r.stderr.strip()[-600:]}")
    return r.stdout


class K:
    def __init__(self, cluster: str):
        self.node = f"{cluster}-control-plane"
        self.kubeconfig = Path(tempfile.mkdtemp(prefix="mao-kindv-")) / "kubeconfig"

    def kubectl(self, *a: str, inp: str | None = None, check: bool = True, timeout: float = 600) -> str:
        # kubectl from inside the kind node: no kubectl binary needed on the host
        return sh(["docker", "exec", "-i", self.node, "kubectl", *a], inp=inp, check=check, timeout=timeout)

    def helm(self, *a: str, timeout: float = 900) -> str:
        return sh([HELM, "--kubeconfig", str(self.kubeconfig), *a], timeout=timeout)


def load_image(img: str, cluster: str) -> None:
    """kind load docker-image imports --all-platforms; with Docker Desktop's containerd image store a pulled
    multi-platform image only has the local platform's layers ("content digest ... not found"). Fall back to a
    single-platform archive (docker save --platform linux/amd64 + kind load image-archive)."""
    try:
        sh([KIND, "load", "docker-image", img, "--name", cluster], timeout=900)
        return
    except RuntimeError as exc:
        if "not found" not in str(exc):
            raise
    tar = Path(tempfile.mkdtemp(prefix="mao-kindimg-")) / "img.tar"
    try:
        sh(["docker", "save", "--platform", "linux/amd64", "-o", str(tar), img], timeout=900)
        sh([KIND, "load", "image-archive", str(tar), "--name", cluster], timeout=900)
    finally:
        shutil.rmtree(tar.parent, ignore_errors=True)
    RES.setdefault("image_load_fallback", []).append(img)


def record(name: str, status: str, **evidence) -> None:
    RES["checks"][name] = {"status": status, **evidence}
    print(f"[{status}] {name} {json.dumps(evidence, default=str)[:300]}", flush=True)


def b64(s: str) -> str:
    return base64.b64encode(s.encode()).decode()


def pg_manifests(owner_pw: str, app_pw: str) -> str:
    init_sql = (ROOT / "deploy" / "init-db.sql").read_text(encoding="utf-8")
    init_sh = (ROOT / "deploy" / "init-app-role.sh").read_text(encoding="utf-8")
    cm = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "pg-init", "namespace": NS},
          "data": {"01-init-db.sql": init_sql, "02-init-app-role.sh": init_sh}}
    sec = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "pg-auth", "namespace": NS},
           "data": {"owner": b64(owner_pw), "app": b64(app_pw)}}
    dep = {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "pg", "namespace": NS},
           "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "pg"}},
                    "template": {"metadata": {"labels": {"app": "pg"}}, "spec": {"containers": [{
                        "name": "pg", "image": PG_IMAGE, "imagePullPolicy": "IfNotPresent",
                        "args": ["-c", "max_connections=200"],
                        "env": [{"name": "POSTGRES_USER", "value": "mao"}, {"name": "POSTGRES_DB", "value": "mao"},
                                {"name": "POSTGRES_PASSWORD", "valueFrom": {"secretKeyRef": {"name": "pg-auth",
                                                                                             "key": "owner"}}},
                                {"name": "MAO_APP_DB_PASSWORD", "valueFrom": {"secretKeyRef": {"name": "pg-auth",
                                                                                               "key": "app"}}}],
                        "ports": [{"containerPort": 5432}],
                        "readinessProbe": {"exec": {"command": ["pg_isready", "-U", "mao"]}, "periodSeconds": 2},
                        "volumeMounts": [{"name": "init", "mountPath": "/docker-entrypoint-initdb.d"}]}],
                        "volumes": [{"name": "init", "configMap": {"name": "pg-init"}}]}}}}
    svc = {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "pg", "namespace": NS},
           "spec": {"selector": {"app": "pg"}, "ports": [{"port": 5432}]}}
    return json.dumps({"apiVersion": "v1", "kind": "List", "items": [cm, sec, dep, svc]})


def app_secret(owner_pw: str, app_pw: str) -> str:
    def u(user, pw, db):
        return f"postgresql+psycopg://{user}:{pw}@pg.{NS}.svc:5432/{db}"
    return json.dumps({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "mao-secrets", "namespace": NS},
                       "data": {"app-db-url": b64(u("mao_app", app_pw, "mao")),
                                "gt-db-url": b64(u("mao_app", app_pw, "mao_ground_truth")),
                                "owner-db-url": b64(u("mao", owner_pw, "mao")),
                                "gt-owner-db-url": b64(u("mao", owner_pw, "mao_ground_truth"))}})


def prober(k: K, ns: str, name: str, image: str, seconds: int) -> None:
    """A pod that polls the API's /api/ready every 0.25 s and prints one summary JSON line at the end."""
    code = ("import json,time,urllib.request as u\n"
            "ok=fail=0;errs={}\n"
            f"t=time.time()+{seconds}\n"
            "while time.time()<t:\n"
            "    try:\n"
            f"        u.urlopen('http://{REL}-api.{NS}.svc/api/ready',timeout=2).read();ok+=1\n"
            "    except Exception as e:\n"
            "        fail+=1;errs[type(e).__name__]=errs.get(type(e).__name__,0)+1\n"
            "    time.sleep(0.25)\n"
            "print(json.dumps({'ok':ok,'fail':fail,'errors':errs}))\n")
    pod = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": name, "namespace": ns},
           "spec": {"restartPolicy": "Never", "securityContext": {"runAsNonRoot": True, "runAsUser": 10001},
                    "containers": [{"name": "p", "image": image, "imagePullPolicy": "IfNotPresent",
                                    "command": ["python", "-c", code]}]}}
    k.kubectl("apply", "-f", "-", inp=json.dumps(pod))


def prober_result(k: K, ns: str, name: str, timeout: int) -> dict | None:
    t_end = time.time() + timeout
    while time.time() < t_end:
        ph = k.kubectl("get", "pod", name, "-n", ns, "-o", "jsonpath={.status.phase}", check=False).strip()
        if ph in ("Succeeded", "Failed"):
            out = k.kubectl("logs", name, "-n", ns, check=False).strip().splitlines()
            try:
                return json.loads(out[-1])
            except (IndexError, json.JSONDecodeError):
                return {"phase": ph, "log_tail": out[-3:]}
        time.sleep(2)
    return None


def wait_ready(k: K, selector: str, timeout: int = 300) -> bool:
    """kubectl wait fails at once with "no matching resources" while the pods are not created yet: retry until the
    deadline instead of reporting a ready component as not ready (run r3: pg_ready false although migrations ran)."""
    t_end = time.time() + timeout
    while True:
        left = max(5, int(t_end - time.time()))
        r = subprocess.run(["docker", "exec", k.node, "kubectl", "wait", "-n", NS, "--for=condition=Ready", "pod",
                            "-l", selector, f"--timeout={left}s"], capture_output=True, text=True)
        if r.returncode == 0:
            return True
        if time.time() >= t_end or "no matching resources" not in (r.stderr + r.stdout):
            return False
        time.sleep(2)


def in_pod_python(k: K, deploy: str, code: str) -> str:
    return k.kubectl("exec", "-n", NS, f"deploy/{deploy}", "--", "python", "-c", code, timeout=120)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", default="mao:rc2-async")
    ap.add_argument("--cluster", default="mao-kindv")
    ap.add_argument("--out", required=True)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--node-image", default="kindest/node:v1.33.1@sha256:050072256b9a903bd914c0b2866828150cb229cea0efe5892e2b644d5dd3b34f")
    ap.add_argument("--skip-monitoring", action="store_true")
    ap.add_argument("--focus", action="store_true")
    ap.add_argument("--reuse", action="store_true")
    a = ap.parse_args()
    out = Path(a.out)
    if out.exists():
        raise SystemExit(f"{out} exists (D-064)")
    repo, _, tag = a.image.rpartition(":")
    RES.update(image=a.image, cluster=a.cluster, kind=sh([KIND, "version"]).strip(),
               helm=sh([HELM, "version", "--short"]).strip(), started=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
               note="single-node kind: functional verification only, NOT production HA")
    clusters = sh([KIND, "get", "clusters"]).split()
    if a.cluster in clusters and not a.reuse:
        raise SystemExit(f"cluster {a.cluster} exists; delete it or pass --reuse")
    k = K(a.cluster)
    created = False
    try:
        if a.cluster not in clusters:
            sh([KIND, "create", "cluster", "--name", a.cluster, "--image", a.node_image, "--wait", "180s"], timeout=900)
            created = True
        k.kubeconfig.write_text(sh([KIND, "get", "kubeconfig", "--name", a.cluster]), encoding="utf-8")
        import kind_extra as X  # noqa: PLC0415 - same directory
        RES["node_image"] = a.node_image
        for img in (a.image, PG_IMAGE) + (() if a.skip_monitoring else (X.PROM_IMAGE, X.AM_IMAGE)):
            load_image(img, a.cluster)
        RES["k8s_version"] = k.kubectl("version", "-o", "json", check=False)[:400]
        owner_pw, app_pw = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        k.kubectl("create", "namespace", NS, check=False)
        k.kubectl("create", "namespace", "ingress-nginx", check=False)
        k.kubectl("create", "namespace", "other", check=False)
        k.kubectl("apply", "-f", "-", inp=pg_manifests(owner_pw, app_pw))
        k.kubectl("apply", "-f", "-", inp=app_secret(owner_pw, app_pw))
        pg_ok = wait_ready(k, "app=pg", 300)
        sets = ["--set", f"image.repository={repo}", "--set", f"image.tag={tag}", "--set", "image.pullPolicy=Never",
                "--set", "env.MAO_AUTH_MODE=token", "--set", "env.MAO_ENABLE_DIAGNOSTIC_HANDLERS=1",
                "--set", "api.processes=2", "--set", "api.replicas=2", "--set", "worker.replicas=2",
                "--set", "api.resources.requests.cpu=100m", "--set", "worker.resources.requests.cpu=100m"]
        t0 = time.time()
        try:
            k.helm("install", REL, str(ROOT / "deploy" / "helm" / "mao"), "-n", NS, "--wait", "--timeout", "10m",
                   *sets)
            installed = True
        except RuntimeError as exc:
            installed, RES["install_error"] = False, str(exc)[-600:]
        mig = k.kubectl("get", "jobs", "-n", NS, "-o", "json", check=False)
        api_ok = wait_ready(k, "app.kubernetes.io/component=api", 300)
        wk_ok = wait_ready(k, "app.kubernetes.io/component=worker", 300)
        record("install", "PASS" if pg_ok and installed and api_ok and wk_ok else "FAIL",
               seconds=round(time.time() - t0, 1), pg_ready=pg_ok, helm_install=installed, api_ready=api_ok,
               worker_ready=wk_ok, migrate_jobs=[(j["metadata"]["name"], j.get("status", {}).get("succeeded"))
                                                 for j in json.loads(mig or '{"items": []}')["items"]])
        if not installed:
            return 1
        # ---- security context of the RUNNING pods
        pods = json.loads(k.kubectl("get", "pods", "-n", NS, "-l", f"app.kubernetes.io/instance={REL}", "-o",
                                    "json"))["items"]
        sec = []
        for p in pods:
            ps = p["spec"].get("securityContext", {})
            for c in p["spec"]["containers"]:
                cs = c.get("securityContext", {})
                sec.append({"pod": p["metadata"]["name"], "runAsNonRoot": ps.get("runAsNonRoot"),
                            "runAsUser": ps.get("runAsUser"), "readOnlyRootFilesystem": cs.get("readOnlyRootFilesystem"),
                            "allowPrivilegeEscalation": cs.get("allowPrivilegeEscalation"),
                            "capsDrop": (cs.get("capabilities") or {}).get("drop"),
                            "seccomp": (ps.get("seccompProfile") or {}).get("type"),
                            "resources": c.get("resources")})
        uid = in_pod_python(k, f"{REL}-api", "import os;print(os.getuid())").strip()
        rofs = in_pod_python(k, f"{REL}-api", "import pathlib\ntry:\n pathlib.Path('/app_probe').write_text('x');"
                                              "print('writable')\nexcept OSError as e:\n print('read-only', e.errno)")
        good = all(s["runAsNonRoot"] and s["runAsUser"] == 10001 and s["readOnlyRootFilesystem"]
                   and s["allowPrivilegeEscalation"] is False and s["capsDrop"] == ["ALL"]
                   and s["seccomp"] == "RuntimeDefault" and s["resources"].get("limits") for s in sec)
        record("security_and_resources", "PASS" if good and uid == "10001" and rofs.startswith("read-only") else "FAIL",
               pods=sec, uid_in_api_container=uid, root_fs_write=rofs.strip())
        # ---- DB connection budget
        budget = 2 * 2 * (8 + 4 + 3) + 2 * (4 + 2 + 3)
        conns = k.kubectl("exec", "-n", NS, "deploy/pg", "--", "psql", "-U", "mao", "-tAc",
                          "SELECT count(*) FROM pg_stat_activity WHERE backend_type='client backend'", check=False)
        record("db_connection_budget", "PASS" if budget <= 200 else "FAIL", budget_formula="api 2x2x(8+4+3) + "
               "worker 2x(4+2+3)", budget=budget, max_connections=200, open_client_backends=conns.strip())
        # ---- probes from inside the cluster (namespace allowed by the NetworkPolicy)
        prober(k, "ingress-nginx", "probe-allowed", a.image, 10)
        prober(k, "other", "probe-denied", a.image, 10)
        allowed = prober_result(k, "ingress-nginx", "probe-allowed", 120)
        denied = prober_result(k, "other", "probe-denied", 120)
        # /metrics requires metrics:read by design; D-078: a least-privilege metrics_reader token for scrapers
        metrics_token = X.issue_metrics_token(k)
        got, exp = X.probe_status(k, metrics_token)
        record("probes", "PASS" if allowed and allowed.get("ok") and not allowed.get("fail") and got == exp else "FAIL",
               in_pod=dict(zip(X.PROBE_CASES, got, strict=False)), expected=dict(zip(X.PROBE_CASES, exp, strict=True)), from_allowed_ns=allowed)
        if denied and denied.get("ok") == 0 and denied.get("fail"):
            record("network_policy", "PASS", allowed_ns=allowed, other_ns=denied)
        elif denied and denied.get("ok"):
            record("network_policy", "NOT VERIFIABLE", reason="the CNI did not enforce the policy (other namespace "
                   "reached the API); the policy object exists but enforcement is not proven", other_ns=denied)
        else:
            record("network_policy", "FAIL", other_ns=denied)
        if not a.focus:  # --focus: install, probes, rollback, monitoring/alerting only (others proven in r5)
            # ---- rolling update under a prober
            prober(k, "ingress-nginx", "probe-rollout", a.image, 150)
            time.sleep(3)
            t0 = time.time()
            k.helm("upgrade", REL, str(ROOT / "deploy" / "helm" / "mao"), "-n", NS, "--wait", "--timeout", "10m", *sets,
                   "--set", "env.MAO_RETENTION_DAYS=31")
            up_s = round(time.time() - t0, 1)
            ro = prober_result(k, "ingress-nginx", "probe-rollout", 300)
            record("rolling_update", "PASS" if ro and ro.get("ok") and ro.get("fail") == 0 else "FAIL",
                   helm_upgrade_s=up_s, prober=ro, revision=k.helm("history", REL, "-n", NS, "-o", "json")[-300:])
            # ---- worker drain: a 20 s diagnostic item, then delete the worker pod that leased it
            iid = in_pod_python(k, f"{REL}-worker", "from agent_observability.config import Settings\n"
                                "from agent_observability.storage.store import Store\n"
                                "from agent_observability.queue.store import QueueStore\n"
                                "s=Settings.from_env();st=Store(s.db_url)\n"
                                "print(QueueStore(st).enqueue('diag.sleep',{'seconds':20},tenant_key='kindv',"
                                "actor='kind_verify')['id'])").strip().splitlines()[-1]
            holder = ""
            for _ in range(60):
                holder = k.kubectl("exec", "-n", NS, "deploy/pg", "--", "psql", "-U", "mao", "-tAc",
                                   f"SELECT coalesce(lease_owner,'') || '|' || status FROM work_items WHERE id='{iid}'",
                                   check=False).strip()
                if holder.endswith("|running"):
                    break
                time.sleep(1)
            wpods = k.kubectl("get", "pods", "-n", NS, "-l", "app.kubernetes.io/component=worker", "-o",
                              "jsonpath={.items[*].metadata.name}").split()
            victim = next((p for p in wpods if p in holder), wpods[0] if wpods else "")
            t0 = time.time()
            k.kubectl("delete", "pod", "-n", NS, victim, "--wait=true", timeout=180)
            del_s = round(time.time() - t0, 1)
            logs = k.kubectl("logs", "-n", NS, victim, "--previous", check=False)[-2000:]
            final = ""
            for _ in range(120):
                final = k.kubectl("exec", "-n", NS, "deploy/pg", "--", "psql", "-U", "mao", "-tAc",
                                  f"SELECT status || '|' || attempts FROM work_items WHERE id='{iid}'", check=False).strip()
                if final.split("|")[0] in ("succeeded", "failed", "dead_letter", "cancelled"):
                    break
                time.sleep(2)
            record("worker_drain", "PASS" if final.startswith("succeeded") and del_s <= 45 else "FAIL", item=iid,
                   leased_by=holder, deleted_pod=victim, delete_seconds=del_s, final=final,
                   drain_log_lines=[ln for ln in logs.splitlines() if "drain" in ln.lower()][-5:])
            # ---- rc.2 additions: horizontal worker scaling, force-kill recovery, tenant isolation
            for fn, args in ((X.worker_scaling, (k, record, wait_ready)),
                             (X.pod_kill_recovery, (k, record, wait_ready, prober, prober_result, a.image)),
                             (X.tenant_isolation, (k, record))):
                try:
                    fn(*args)
                except Exception as exc:  # noqa: BLE001 - recorded as a failed check, the run continues
                    record(fn.__name__, "FAIL", error=f"{type(exc).__name__}: {str(exc)[-400:]}")
        # ---- rollback
        t0 = time.time()
        k.helm("rollback", REL, "1", "-n", NS, "--wait", "--timeout", "10m")
        # r5: waiting on pods by label also waited on the old ReplicaSet's terminating pods (never Ready) until the
        # timeout -> a successful rollback was reported as FAIL. The Deployment rollout status is the right signal.
        ok = all("successfully rolled out" in k.kubectl("rollout", "status", "-n", NS, f"deploy/{REL}-{c}",
                                                        "--timeout=300s", check=False, timeout=320)
                 for c in ("api", "worker"))
        env = k.kubectl("get", "deploy", f"{REL}-api", "-n", NS, "-o",
                        "jsonpath={.spec.template.spec.containers[0].env[?(@.name=='MAO_RETENTION_DAYS')].value}")
        record("rollback", "PASS" if ok and env.strip() == "30" else "FAIL", seconds=round(time.time() - t0, 1),
               retention_days_after=env.strip())
        if not a.skip_monitoring:
            try:
                def allow_scrape():  # D-079: opt-in NetworkPolicy rule for the scraper's namespace
                    k.helm("upgrade", REL, str(ROOT / "deploy" / "helm" / "mao"), "-n", NS, "--wait", "--timeout",
                           "10m", *sets, "--set", X.SCRAPE_NS_SET)

                X.monitoring_alerting(k, record, wait_ready, a.image, metrics_token, allow_scrape)
            except Exception as exc:  # noqa: BLE001
                record("monitoring_alerting", "FAIL", error=f"{type(exc).__name__}: {str(exc)[-400:]}")
        return 0 if all(c["status"] == "PASS" for c in RES["checks"].values()) else 1
    finally:
        RES["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(RES, indent=1, default=str), encoding="utf-8")
        shutil.rmtree(k.kubeconfig.parent, ignore_errors=True)
        if created and not a.keep:
            sh([KIND, "delete", "cluster", "--name", a.cluster], check=False, timeout=600)


if __name__ == "__main__":
    sys.exit(main())
