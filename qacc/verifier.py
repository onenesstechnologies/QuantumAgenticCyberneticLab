"""Independent verifier process.

Run as `python -m qacc.verifier <campaign_dir>`. It does not trust the runner:

  1. re-hashes every artifact and the manifest itself,
  2. replays each round's deterministic core from the recorded configuration
     (and, for model rounds, from the *recorded* model output) and compares the
     result with the digest the runner claimed,
  3. checks that any claim about model output is literally present in the
     recorded response artifact,
  4. writes the verdict. Only this module may set `verified: true`.
"""
from __future__ import annotations

import json
import os
import sys
import time

from .evidence import sha256_bytes, verify_manifest


def _benchmark_eval(spec: dict) -> dict:
    from . import benchmark as B
    fn = B.METHODS[spec["method"]]
    res = B.evaluate(fn, spec["seeds"], n_agents=spec.get("n_agents", 10),
                     budget=spec.get("budget", 60), clean=spec.get("clean", 4),
                     mode=spec.get("mode", "noise"), **spec.get("params", {}))
    return {"digest": res["metrics"]["digest"], "metrics": res["metrics"]}


def _reference_check(spec: dict) -> dict:
    from . import benchmark as B
    r = B.reference_check(spec["seeds"])
    return {"passed": r["passed"], "total": r["total"], "ok": r["ok"]}


def _interpreter_replay(spec: dict) -> dict:
    from .interpreter import Interpreter
    it = Interpreter(spec.get("program"), boundary=spec.get("boundary", 1))
    r = it.replay(spec["log"])
    return {"digest": r["digest"], "program": r["program"]}


def _forward_inverse(spec: dict) -> dict:
    from .interpreter import Interpreter
    it = Interpreter(spec.get("program"), boundary=spec.get("boundary", 1))
    r = it.forward_inverse_check(spec["log"])
    return {"identical": r["identical"], "forward": r["forward"],
            "roundtrip": r["roundtrip"]}


def _two_language(spec: dict) -> dict:
    from . import benchmark as B
    pairs = [tuple(p) for p in spec["pairs"]]
    return {"est": list(B.candidate(B.counts(pairs)))}


REPLAY = {"benchmark_eval": _benchmark_eval,
          "reference_check": _reference_check,
          "interpreter_replay": _interpreter_replay,
          "forward_inverse": _forward_inverse,
          "two_language": _two_language}


def _check_text_claims(round_dir: str, claims: list[dict]) -> list[str]:
    problems = []
    for c in claims or []:
        p = os.path.join(round_dir, c["artifact"])
        if not os.path.exists(p):
            problems.append("claim artifact missing: %s" % c["artifact"])
            continue
        with open(p, encoding="utf-8", errors="replace") as f:
            text = f.read()
        for needle in c["must_contain"]:
            if needle not in text:
                problems.append("claim not supported by %s: %r"
                                % (c["artifact"], needle[:80]))
    return problems


def verify_round(round_dir: str) -> dict:
    started = time.time()
    v = verify_manifest(round_dir)
    problems = list(v.get("problems", []))
    rid = os.path.basename(round_dir)
    if not v.get("ok"):
        return {"round_id": rid, "verified": False, "problems": problems,
                "replay": None}
    manifest = v["manifest"]
    specs = manifest.get("replays")
    if not specs:
        specs = [manifest["replay"]] if manifest.get("replay") else []
    replay_out = None
    kinds = []
    for spec in specs:
        kind = spec.get("kind")
        kinds.append(kind)
        fn = REPLAY.get(kind)
        if fn is None:
            problems.append("unknown replay kind %r" % kind)
            continue
        try:
            replay_out = fn(spec)
        except Exception as e:  # noqa: BLE001
            problems.append("replay %s raised %s: %s"
                            % (kind, type(e).__name__, e))
            continue
        if spec.get("expect") is not None:
            if "digest" in replay_out:
                got = replay_out["digest"]
            else:
                got = json.dumps({k: replay_out.get(k) for k in
                                  sorted(replay_out)}, sort_keys=True)
            if got != spec["expect"]:
                problems.append("replay %s mismatch: verifier=%s runner=%s"
                                % (kind, str(got)[:64], str(spec["expect"])[:64]))
    problems += _check_text_claims(round_dir, manifest.get("text_claims", []))
    return {"round_id": rid, "verified": not problems, "problems": problems,
            "manifest_sha256": v.get("manifest_sha256"),
            "replay_kind": ",".join(str(k) for k in kinds),
            "n_replays": len(specs),
            "replay_digest": (replay_out or {}).get("digest"),
            "checked_unix": round(time.time(), 3),
            "elapsed_s": round(time.time() - started, 3)}


def _canonical(summary: dict) -> dict:
    """The part of a summary that a re-run must reproduce byte for byte.

    Wall-clock stamps and elapsed times are excluded on purpose: they describe
    the run, not the evidence, so a second verification of the same artefacts
    has to yield the same digest. Anything that could carry a machine-specific
    path is excluded for the same reason.
    """
    verdicts = []
    for v in summary.get("verdicts", []):
        verdicts.append({
            "round_id": v.get("round_id"),
            "verified": bool(v.get("verified")),
            "problems": list(v.get("problems") or []),
            "manifest_sha256": v.get("manifest_sha256"),
            "replay_kind": v.get("replay_kind"),
            "n_replays": v.get("n_replays"),
            "replay_digest": v.get("replay_digest"),
        })
    return {
        "rounds_seen": summary.get("rounds_seen"),
        "rounds_verified": summary.get("rounds_verified"),
        "rounds_failed": summary.get("rounds_failed"),
        "verified_round_ids": list(summary.get("verified_round_ids") or []),
        "failed": [{"round": f.get("round"), "problems": list(f.get("problems") or [])}
                   for f in (summary.get("failed") or [])],
        "verifier": summary.get("verifier"),
        "verdicts": verdicts,
    }


def summary_digest(summary: dict) -> str:
    """SHA-256 over the reproducible projection of a summary.

    Two verifications of the same campaign directory produce the same value,
    so the digest can be published and checked by a third party.
    """
    blob = json.dumps(_canonical(summary), sort_keys=True, separators=(",", ":"))
    return sha256_bytes(blob.encode())


def verify_campaign(campaign_dir: str) -> dict:
    rounds = sorted(d for d in os.listdir(campaign_dir)
                    if os.path.isdir(os.path.join(campaign_dir, d))
                    and d.startswith("round_"))
    out_dir = os.path.join(campaign_dir, "verify")
    os.makedirs(out_dir, exist_ok=True)
    verdicts = [verify_round(os.path.join(campaign_dir, r)) for r in rounds]
    for v in verdicts:
        with open(os.path.join(out_dir, v["round_id"] + ".json"), "w",
                  encoding="utf-8") as f:
            json.dump(v, f, indent=2, sort_keys=True)
    verified = sum(1 for v in verdicts if v["verified"])
    summary = {
        "campaign_dir": campaign_dir,
        "rounds_seen": len(rounds),
        "rounds_verified": verified,
        "rounds_failed": len(rounds) - verified,
        "verified_round_ids": [v["round_id"] for v in verdicts if v["verified"]],
        "failed": [{"round": v["round_id"], "problems": v["problems"]}
                   for v in verdicts if not v["verified"]],
        "verifier": "qacc.verifier",
        "checked_unix": round(time.time(), 3),
        "verdicts": verdicts,
    }
    summary["summary_sha256"] = summary_digest(summary)
    summary["summary_sha256_covers"] = (
        "rounds_seen/verified/failed, verified_round_ids, per-round problems, "
        "manifest_sha256, replay kind, replay count and replay digest. "
        "Wall-clock stamps, elapsed times and filesystem paths are excluded, "
        "so re-verifying the same artefacts reproduces this digest.")
    with open(os.path.join(out_dir, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, sort_keys=True)
    return summary


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: python -m qacc.verifier <campaign_dir>")
        return 2
    s = verify_campaign(argv[1])
    print("verifier: %d/%d rounds verified"
          % (s["rounds_verified"], s["rounds_seen"]))
    for f in s["failed"]:
        print("  FAILED %s" % f["round"])
        for p in f["problems"]:
            print("    - %s" % p)
    print("summary_sha256=%s" % s["summary_sha256"])
    return 0 if s["rounds_failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
