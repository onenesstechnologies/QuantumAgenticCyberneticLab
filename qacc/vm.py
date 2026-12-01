"""Per-worker agent coding VM.

Each Hermes worker gets an isolated workspace directory, a scrubbed
environment (host credentials are whitelisted *out*, never in), enforced wall
clock / CPU / address-space / output / disk quotas, and a content-addressed
patch capture so every artifact it produces can be hashed and reviewed.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time

IS_WIN = sys.platform.startswith("win")

# Only these host variables may enter a worker process.
ENV_ALLOW = {
    "PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE",
    "LANG", "LC_ALL", "PYTHONPATH", "PYTHONIOENCODING", "PYTHONHASHSEED",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "COMSPEC", "PATHEXT",
}
# Belt and braces: even inside the allow list these are dropped.
ENV_DENY_TOKENS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL",
                   "RENDER", "GITHUB", "DEEPSEEK", "OLLAMA", "AWS", "SSH")

DEFAULT_LIMITS = {"wall_s": 60, "cpu_s": 30, "mem_mb": 512, "disk_mb": 8,
                   "stdout_chars": 200_000}


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def scrub_env(extra: dict | None = None) -> dict:
    env = {}
    for k, v in os.environ.items():
        if k not in ENV_ALLOW:
            continue
        if any(t in k.upper() for t in ENV_DENY_TOKENS):
            continue
        env[k] = v
    env["PYTHONHASHSEED"] = "0"
    env["PYTHONIOENCODING"] = "utf-8"
    env["QACC_SANDBOX"] = "1"  # the gateway is the only sanctioned model path
    for k, v in (extra or {}).items():
        if any(t in k.upper() for t in ENV_DENY_TOKENS):
            continue
        env[k] = str(v)
    return env


class AgentVM:
    """One isolated workspace for one worker."""

    def __init__(self, worker_id: str, root: str | None = None,
                 limits: dict | None = None, branch: str | None = None):
        self.worker_id = worker_id
        self.branch = branch or ("hermes/" + worker_id)
        self.limits = dict(DEFAULT_LIMITS)
        self.limits.update(limits or {})
        base = root or os.path.join(tempfile.gettempdir(), "qacc_vm")
        self.root = os.path.abspath(base)
        self.dir = os.path.join(self.root, worker_id)
        os.makedirs(self.dir, exist_ok=True)
        self.created = time.time()
        self.files_written: list[str] = []
        self.runs: list[dict] = []
        self.violations: list[str] = []

    # ---- filesystem ----------------------------------------------------
    def used_mb(self) -> float:
        total = 0
        for base, _dirs, names in os.walk(self.dir):
            for n in names:
                try:
                    total += os.path.getsize(os.path.join(base, n))
                except OSError:
                    pass
        return total / (1024 * 1024)

    def write(self, relpath: str, content: str) -> dict:
        dest = os.path.join(self.dir, relpath.replace("\\", "/").lstrip("/"))
        norm = os.path.abspath(dest)
        if not (norm == self.dir or norm.startswith(self.dir + os.sep)):
            raise ValueError("path escapes workspace: %r" % relpath)
        incoming = len(content.encode()) / (1024 * 1024)
        if self.used_mb() + incoming > self.limits["disk_mb"]:
            self.violations.append("disk_quota_exceeded:%s" % relpath)
            raise RuntimeError("disk quota %s MB exceeded in %s"
                               % (self.limits["disk_mb"], self.worker_id))
        os.makedirs(os.path.dirname(norm), exist_ok=True)
        with open(norm, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        self.files_written.append(relpath)
        return {"path": relpath, "bytes": len(content.encode()),
                "sha256": sha256_file(norm)}

    # ---- execution -----------------------------------------------------
    def _rlimit_prefix(self) -> list[str]:
        """POSIX: enforce CPU and address space with a wrapper."""
        if IS_WIN:
            return []
        code = (
            "import resource,runpy,sys;"
            "resource.setrlimit(resource.RLIMIT_CPU,(%d,%d));"
            "resource.setrlimit(resource.RLIMIT_AS,(%d,%d));"
            "sys.argv=sys.argv[1:];"
            "runpy.run_path(sys.argv[0],run_name='__main__')"
        ) % (int(self.limits["cpu_s"]), int(self.limits["cpu_s"]) + 2,
             int(self.limits["mem_mb"]) * 1024 * 1024,
             int(self.limits["mem_mb"]) * 1024 * 1024)
        return [sys.executable, "-c", code]

    def run_python(self, relpath: str, args: list[str] | None = None,
                   stdin_text: str = "") -> dict:
        """Run a python file inside the workspace under quotas."""
        script = os.path.join(self.dir, relpath.replace("\\", "/"))
        cmd = self._rlimit_prefix() + [script] + list(args or [])
        t0 = time.time()
        rec = {"worker_id": self.worker_id, "file": relpath,
               "argv": ["python", relpath] + list(args or []),
               "limits": self.limits}
        try:
            proc = subprocess.run(
                cmd, cwd=self.dir, env=scrub_env(),
                input=stdin_text.encode() if stdin_text else None,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=self.limits["wall_s"])
            rec.update(exit_status=proc.returncode,
                       stdout=proc.stdout.decode("utf-8", "replace"),
                       stderr=proc.stderr.decode("utf-8", "replace"),
                       timed_out=False)
        except subprocess.TimeoutExpired as e:
            rec.update(exit_status=124, timed_out=True,
                       stdout=(e.stdout or b"").decode("utf-8", "replace"),
                       stderr=(e.stderr or b"").decode("utf-8", "replace"))
            self.violations.append("wall_timeout:%s" % relpath)
        except Exception as e:  # noqa: BLE001
            rec.update(exit_status=125, stdout="", timed_out=False,
                       stderr="%s: %s" % (type(e).__name__, e))
        rec["elapsed_s"] = round(time.time() - t0, 3)
        cap = int(self.limits["stdout_chars"])
        for k in ("stdout", "stderr"):
            if len(rec[k]) > cap:
                rec[k] = rec[k][:cap]
                rec[k + "_truncated"] = True
        rec["ok"] = rec["exit_status"] == 0 and not rec["timed_out"]
        rec["limits_enforced"] = (["wall_s", "stdout_chars", "disk_mb"]
                                  + ([] if IS_WIN else ["cpu_s", "mem_mb"]))
        self.runs.append(rec)
        return rec

    # ---- evidence ------------------------------------------------------
    def patch(self) -> dict:
        """Content-addressed record of everything this worker produced."""
        entries = []
        for base, _dirs, names in os.walk(self.dir):
            for n in sorted(names):
                full = os.path.join(base, n)
                rel = os.path.relpath(full, self.dir).replace("\\", "/")
                entries.append({"path": rel, "bytes": os.path.getsize(full),
                                "sha256": sha256_file(full)})
        entries.sort(key=lambda e: e["path"])
        blob = "\n".join("%s %s" % (e["sha256"], e["path"]) for e in entries)
        return {"worker_id": self.worker_id, "branch": self.branch,
                "dir": self.dir, "files": entries,
                "patch_sha256": hashlib.sha256(blob.encode()).hexdigest(),
                "violations": list(self.violations), "runs": len(self.runs),
                "run_log": [{"file": r["file"], "exit_status": r["exit_status"],
                             "elapsed_s": r["elapsed_s"]} for r in self.runs]}

    def env_report(self) -> dict:
        env = scrub_env()
        leaked = [k for k in env
                  if any(t in k.upper() for t in ENV_DENY_TOKENS)]
        return {"worker_id": self.worker_id, "keys_visible": sorted(env),
                "denied_keys_present": leaked, "clean": not leaked}

    def destroy(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)
