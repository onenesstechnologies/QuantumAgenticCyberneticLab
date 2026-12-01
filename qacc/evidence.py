"""Round evidence: artifacts, hashes, manifests.

The experiment runner owns the evidence; the verifier owns the verdict. Nothing
here can set `verified` -- only `qacc.verifier` writes verdicts.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
import sys
import time


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def code_revision(repo_dir: str) -> dict:
    try:
        rev = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo_dir,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             timeout=20).stdout.decode().strip()
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=repo_dir,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               timeout=20).stdout.decode().strip()
        return {"commit": rev or "unknown", "dirty": bool(dirty)}
    except Exception as e:  # noqa: BLE001
        return {"commit": "unavailable", "dirty": None,
                "error": "%s: %s" % (type(e).__name__, e)}


class RoundEvidence:
    """One round's artifact directory plus a hashed manifest."""

    def __init__(self, root: str, round_id: str):
        self.round_id = round_id
        self.dir = os.path.join(root, round_id)
        os.makedirs(self.dir, exist_ok=True)
        self.artifacts: list[dict] = []
        self.started = time.time()

    def path(self, name: str) -> str:
        p = os.path.join(self.dir, name.replace("\\", "/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        return p

    def write_text(self, name: str, text: str) -> dict:
        p = self.path(name)
        data = text.encode("utf-8")
        with open(p, "wb") as f:
            f.write(data)
        entry = {"name": name, "bytes": len(data), "sha256": sha256_bytes(data)}
        self.artifacts.append(entry)
        return entry

    def write_json(self, name: str, obj) -> dict:
        return self.write_text(name, json.dumps(obj, indent=2, sort_keys=True))

    def capture(self, meta: dict) -> dict:
        """Record the run context: command, revision, models, workers, config."""
        base = {
            "round_id": self.round_id,
            "command": " ".join([sys.executable] + sys.argv),
            "argv": list(sys.argv),
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "started_unix": round(self.started, 3),
            "host_env_keys": sorted(k for k in os.environ
                                    if any(t in k.upper() for t in
                                           ("KEY", "TOKEN", "SECRET"))),
        }
        base.update(meta)
        return self.write_json("round.json", base)

    def finalize(self, verdict_inputs: dict) -> dict:
        """Write the manifest. `verdict` is deliberately left null."""
        manifest = {
            "round_id": self.round_id,
            "created_unix": round(time.time(), 3),
            "duration_s": round(time.time() - self.started, 3),
            "artifacts": sorted(self.artifacts, key=lambda a: a["name"]),
            "n_artifacts": len(self.artifacts),
            "verdict": None,
            "verified": False,
            "verdict_owner": "qacc.verifier",
            **verdict_inputs,
        }
        blob = json.dumps(manifest, sort_keys=True, separators=(",", ":"))
        manifest["manifest_sha256"] = sha256_bytes(blob.encode())
        with open(self.path("manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2, sort_keys=True)
        return manifest


def verify_manifest(round_dir: str) -> dict:
    """Recompute every hash and the manifest hash. Returns a check record."""
    mpath = os.path.join(round_dir, "manifest.json")
    problems: list[str] = []
    if not os.path.exists(mpath):
        return {"ok": False, "problems": ["manifest.json missing"],
                "round_dir": round_dir}
    with open(mpath, encoding="utf-8") as f:
        manifest = json.load(f)
    expected_hash = manifest.pop("manifest_sha256", None)
    blob = json.dumps(manifest, sort_keys=True, separators=(",", ":"))
    recomputed = sha256_bytes(blob.encode())
    if expected_hash != recomputed:
        problems.append("manifest_sha256 mismatch: file=%s recomputed=%s"
                        % (expected_hash, recomputed))
    for art in manifest.get("artifacts", []):
        p = os.path.join(round_dir, art["name"])
        if not os.path.exists(p):
            problems.append("missing artifact %s" % art["name"])
            continue
        with open(p, "rb") as f:
            got = sha256_bytes(f.read())
        if got != art["sha256"]:
            problems.append("artifact hash mismatch %s: %s != %s"
                            % (art["name"], got, art["sha256"]))
    return {"ok": not problems, "problems": problems, "round_dir": round_dir,
            "manifest": manifest, "manifest_sha256": recomputed}
