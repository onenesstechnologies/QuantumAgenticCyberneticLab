"""Worker accountability: fabrication, plagiarism and stagnation handling.

Rules enforced in code, not by prose:

* A worker may not mark a round complete. Completion comes from a manifest
  artifact that the runner wrote and the verifier re-hashed.
* A claim of completion without a matching artifact hash is fabrication: the
  worker is terminated, replaced, its audit record is kept, and the assignment
  resumes from the last independently verified checkpoint.
* A proposal whose normalised code hash already exists in the archive is a
  plagiarism *suspect*; termination requires verifier/human review, and properly
  credited reuse for baselines is allowed.
* Repeated identical proposals without the required revision are terminated
  after the unmet acceptance criteria are documented.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

_WS = re.compile(r"\s+")
_COMMENT = re.compile(r"(#.*?$|//.*?$|/\*.*?\*/|'''.*?'''|\"\"\".*?\"\"\")",
                      re.S | re.M)


def normalize_code(text: str) -> str:
    stripped = _COMMENT.sub("", text or "")
    return _WS.sub(" ", stripped).strip()


def code_hash(text: str) -> str:
    return hashlib.sha256(normalize_code(text).encode()).hexdigest()


class Ledger:
    """Append-only experiment ledger: proposals, results, audit records."""

    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        if not os.path.exists(path):
            with open(path, "w", encoding="utf-8") as f:
                f.write("")

    def append(self, kind: str, payload: dict) -> dict:
        rec = {"kind": kind, "unix": round(time.time(), 3), **payload}
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")
        return rec

    def read(self) -> list[dict]:
        out = []
        with open(self.path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass
        return out

    def hashes(self, kind: str, field: str = "hash") -> set[str]:
        return {r.get(field) for r in self.read() if r.get("kind") == kind}


class Accountability:
    def __init__(self, ledger: Ledger, archive_dir: str):
        self.ledger = ledger
        self.archive_dir = archive_dir
        os.makedirs(archive_dir, exist_ok=True)
        self.workers: dict[str, dict] = {}
        self.terminations: list[dict] = []
        self._seq = 0

    # ---- worker lifecycle ---------------------------------------------
    def register(self, worker_id: str, model: str, pool: str) -> dict:
        rec = {"worker_id": worker_id, "model": model, "pool": pool,
               "registered_unix": round(time.time(), 3), "status": "active",
               "claims": 0, "rejections": 0, "proposals": 0}
        self.workers[worker_id] = rec
        self.ledger.append("worker_register", {"worker_id": worker_id,
                                               "model": model, "pool": pool})
        return rec

    def replace(self, worker_id: str, reason: str) -> str:
        self._seq += 1
        new_id = "%s.r%d" % (worker_id.split(".r")[0], self._seq)
        old = self.workers.get(worker_id, {})
        self.register(new_id, old.get("model", "?"), old.get("pool", "?"))
        return new_id

    def terminate(self, worker_id: str, reason: str, detail: dict) -> dict:
        rec = {"worker_id": worker_id, "reason": reason, "detail": detail,
               "unix": round(time.time(), 3)}
        if worker_id in self.workers:
            self.workers[worker_id]["status"] = "terminated"
        self.terminations.append(rec)
        self.ledger.append("worker_terminated", rec)
        rec["replacement"] = self.replace(worker_id, reason)
        return rec

    # ---- gates ---------------------------------------------------------
    def check_claim(self, worker_id: str, claim: dict) -> dict:
        """A 'round complete' claim must be backed by a real artifact hash."""
        self.workers.setdefault(worker_id, {"status": "active", "claims": 0})
        self.workers[worker_id]["claims"] = self.workers[worker_id].get("claims", 0) + 1
        manifest_path = claim.get("manifest")
        claimed_hash = claim.get("artifact_sha256")
        ok = False
        detail = {"manifest": manifest_path, "artifact_sha256": claimed_hash}
        if manifest_path and os.path.exists(manifest_path):
            try:
                with open(manifest_path, encoding="utf-8") as f:
                    manifest = json.load(f)
                hashes = {a["sha256"] for a in manifest.get("artifacts", [])}
                mhash = manifest.get("manifest_sha256")
                ok = bool(claimed_hash) and (claimed_hash in hashes
                                             or claimed_hash == mhash)
                detail["manifest_artifacts"] = len(hashes)
            except Exception as e:  # noqa: BLE001
                detail["error"] = "%s: %s" % (type(e).__name__, e)
        else:
            detail["error"] = "manifest_missing"
        verdict = {"worker_id": worker_id, "accepted": ok,
                   "round": claim.get("round"), "detail": detail}
        if not ok:
            verdict["action"] = self.terminate(
                worker_id, "fabricated_completion_claim",
                {"claim": claim, "detail": detail})
            verdict["rejected"] = True
            self.workers[worker_id]["rejections"] = (
                self.workers[worker_id].get("rejections", 0) + 1)
        self.ledger.append("claim_verdict", verdict)
        return verdict


    def check_proposal(self, worker_id: str, text: str, params: dict,
                       improved: bool = True) -> dict:
        """Duplicate / stagnation gate. Never auto-terminates for plagiarism."""
        h = code_hash(text)
        params_digest = hashlib.sha256(
            json.dumps(params, sort_keys=True).encode()).hexdigest()[:16]
        known_codes = self.ledger.hashes("proposal_code")
        self.workers.setdefault(worker_id, {"status": "active", "proposals": 0})
        self.workers[worker_id]["proposals"] = (
            self.workers[worker_id].get("proposals", 0) + 1)
        self.ledger.append("proposal_code", {"worker_id": worker_id, "hash": h})
        self.ledger.append("proposal_params", {"worker_id": worker_id,
                                               "hash": params_digest,
                                               "improved": improved})
        out = {"worker_id": worker_id, "code_hash": h[:16],
               "params_digest": params_digest,
               "duplicate_code": h in known_codes,
               "improved": improved}
        if h in known_codes:
            out.update(requires_review=True, action="review_required",
                       note="matching code found in the local archive; "
                            "termination needs verifier or human review")
            self.ledger.append("plagiarism_suspect", out)
            return out
        streak = 0
        for rec in reversed(self.ledger.read()):
            if rec.get("kind") != "proposal_params":
                continue
            if rec.get("worker_id") != worker_id:
                if streak:
                    break
                continue
            if rec.get("hash") != params_digest or rec.get("improved"):
                break
            streak += 1
        out["stagnant_streak"] = streak
        if streak >= 3:
            out["action"] = self.terminate(
                worker_id, "stagnation_without_revision",
                {"params_digest": params_digest, "streak": streak,
                 "acceptance_criteria": "a materially different proposal, or a "
                                        "test showing the previous one improved"})
        return out

    def summary(self) -> dict:
        return {"workers": len(self.workers),
                "active": sum(1 for w in self.workers.values()
                              if w.get("status") == "active"),
                "terminations": self.terminations,
                "n_terminations": len(self.terminations)}
