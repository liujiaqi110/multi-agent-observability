"""D-077: in Kubernetes the API crash-looped -- PROMETHEUS_MULTIPROC_DIR=/tmp/prom, but /tmp is an emptyDir (read-only
root file system) that hides whatever the image has there, so prometheus_client could not open /tmp/prom/*.db.
Every rendered container that sets PROMETHEUS_MULTIPROC_DIR must mount a volume at exactly that path."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
HELM = os.environ.get("MAO_HELM") or shutil.which("helm") or (r"E:\AI\.tools\helm.exe" if os.name == "nt" else "")


@pytest.mark.skipif(not HELM or not Path(HELM).exists(), reason="helm not installed")
def test_every_multiproc_dir_is_a_mounted_volume():
    out = subprocess.run([HELM, "template", "t", str(ROOT / "deploy" / "helm" / "mao")], capture_output=True,
                         text=True, check=True).stdout
    checked = 0
    for doc in yaml.safe_load_all(out):
        if not doc or doc.get("kind") not in ("Deployment", "Job"):
            continue
        for c in doc["spec"]["template"]["spec"]["containers"]:
            env = {e["name"]: e.get("value") for e in c.get("env", [])}
            d = env.get("PROMETHEUS_MULTIPROC_DIR")
            if not d:
                continue
            mounts = {m["mountPath"] for m in c.get("volumeMounts", [])}
            assert d in mounts, f"{doc['metadata']['name']}: {d} is not a mounted volume (D-077)"
            assert c.get("securityContext", {}).get("readOnlyRootFilesystem") is True
            checked += 1
    assert checked >= 3  # api, worker, migrate job


@pytest.mark.skipif(not HELM or not Path(HELM).exists(), reason="helm not installed")
def test_d081_metrics_service_keeps_not_ready_pods_scrapeable():
    out = subprocess.run([HELM, "template", "t", str(ROOT / "deploy" / "helm" / "mao")], capture_output=True,
                         text=True, check=True).stdout
    svc = [d for d in yaml.safe_load_all(out) if d and d.get("kind") == "Service"
           and d["metadata"]["name"] == "t-api-metrics"]
    assert svc, "D-081: a dedicated metrics Service is required"
    spec = svc[0]["spec"]
    assert spec.get("publishNotReadyAddresses") is True and spec.get("clusterIP") == "None"
    assert spec["selector"]["app.kubernetes.io/component"] == "api"
