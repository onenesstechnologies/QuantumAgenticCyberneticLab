"""Campaign driver: run the 20 rounds, then hand the evidence to the verifier.

Counts are kept separate on purpose: rounds attempted, rounds completed, rounds
independently verified. A round that the runner finished but the verifier could
not replay does not count as verified, and no prose from a worker can change
that.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

from . import benchmark as B
from .accountability import Accountability, Ledger, code_hash
from .gateway import from_env
from .rounds import ROUNDS, RoundCtx, DEV, HELDOUT, N_AGENTS, BUDGET, CLEAN


def _accountability_demo(acct: Accountability, first_manifest: str) -> dict:
    """Prove the gates work by feeding them one honest and three bad cases."""
    out = {}
    acct.register("demo-A00", "model-a", "A")
    acct.register("demo-A01", "model-a", "A")
    acct.register("demo-A02", "model-a", "A")

    real_hash = None
    if first_manifest and os.path.exists(first_manifest):
        with open(first_manifest, encoding="utf-8") as f:
            man = json.load(f)
        if man.get("artifacts"):
            real_hash = man["artifacts"][0]["sha256"]
    out["honest_claim"] = acct.check_claim(
        "demo-A00", {"round": "round_01", "manifest": first_manifest,
                     "artifact_sha256": real_hash})
    out["fabricated_claim"] = acct.check_claim(
        "demo-A01", {"round": "round_07", "manifest": first_manifest,
                     "artifact_sha256": "0" * 64})
    out["claim_without_manifest"] = acct.check_claim(
        "demo-A02", {"round": "round_09", "manifest": "", "artifact_sha256": None})

    code = "def decode(pairs):\n    return candidate(counts(pairs))\n"
    acct.register("demo-B00", "model-b", "B")
    acct.register("demo-B01", "model-b", "B")
    out["first_proposal"] = acct.check_proposal("demo-B00", code, {"gamma": 2.0})
    out["copied_proposal"] = acct.check_proposal("demo-B01", code, {"gamma": 3.0})
    acct.register("demo-C00", "model-a", "A")
    stagn = []
    for i in range(4):
        # a genuinely different source text per attempt, so the stagnation rule
        # is the one under test rather than the duplicate-code rule
        code_i = ("def decode_v%d(pairs):\n"
                  "    return candidate(counts(pairs))\n" % i)
        stagn.append(acct.check_proposal("demo-C00", code_i, {"gamma": 2.0},
                                        improved=False))
    out["stagnation_streak"] = [s.get("stagnant_streak") for s in stagn]
    out["stagnation_actions"] = [("terminated"
                                  if isinstance(s.get("action"), dict)
                                  else s.get("action")) for s in stagn]
    out["stagnation_terminated"] = any(isinstance(s.get("action"), dict)
                                       for s in stagn)
    out["duplicate_review_only"] = bool(
        out.get("copied_proposal", {}).get("action") == "review_required")
    out["note"] = ("fabrication terminates immediately; a code match only "
                   "requests review; stagnation terminates after 3 unrepaired "
                   "repeats")
    return out


def _paired_stats(method_a: str, method_b: str, seeds) -> dict:
    """Paired comparison of observations used and accuracy on the same seeds."""
    ra = B.evaluate(B.METHODS[method_a], seeds, n_agents=N_AGENTS,
                    budget=BUDGET, clean=CLEAN)
    rb = B.evaluate(B.METHODS[method_b], seeds, n_agents=N_AGENTS,
                    budget=BUDGET, clean=CLEAN)
    pa = ra["metrics"]["pairs_list"]
    pb = rb["metrics"]["pairs_list"]
    diffs = [x - y for x, y in zip(pa, pb)]
    n = len(diffs)
    mean = sum(diffs) / n
    var = sum((d - mean) ** 2 for d in diffs) / max(1, n - 1)
    sd = var ** 0.5
    out = {"a": method_a, "b": method_b, "seeds": n,
           "mean_pairs_a": round(sum(pa) / n, 3),
           "mean_pairs_b": round(sum(pb) / n, 3),
           "mean_diff": round(mean, 3), "sd_diff": round(sd, 3),
           "pct_fewer_a": round(100 * (1 - (sum(pa) / n) / (sum(pb) / n)), 2),
           "success_a": ra["metrics"]["success_rate"],
           "success_b": rb["metrics"]["success_rate"]}
    try:
        from scipy import stats
        t = stats.ttest_rel(pa, pb)
        out["paired_t_p"] = float("%.4g" % float(t.pvalue))
        try:
            w = stats.wilcoxon(pa, pb)
            out["wilcoxon_p"] = float("%.4g" % float(w.pvalue))
        except Exception:  # noqa: BLE001
            pass
    except Exception as e:  # noqa: BLE001
        out["stats_error"] = "%s: %s" % (type(e).__name__, e)
    return out


def run(out_dir: str, live: bool = True, only: list[int] | None = None,
        progress=None) -> dict:
    """Run the campaign.

    `progress` is an optional callback called as progress(done, round_id) after
    each round, so a caller can show a live counter. It can never change the
    outcome: it is called after the round has already been recorded.
    """
    os.makedirs(out_dir, exist_ok=True)
    gw = from_env()
    ledger = Ledger(os.path.join(out_dir, "ledger.jsonl"))
    acct = Accountability(ledger, os.path.join(out_dir, "archive"))
    ctx = RoundCtx(out_dir, gw, live=live, acct=acct)

    results = []
    for idx, fn in enumerate(ROUNDS, start=1):
        if only and idx not in only:
            continue
        t0 = time.time()
        try:
            rec = fn(ctx)
            rec["status"] = "completed"
        except Exception as e:  # noqa: BLE001
            import traceback
            rec = {"round_id": fn.__name__, "status": "error",
                   "error": "%s: %s" % (type(e).__name__, e),
                   "traceback": traceback.format_exc()[-1500:]}
        rec["attempt"] = idx
        rec["elapsed_s"] = round(time.time() - t0, 2)
        results.append(rec)
        if progress is not None:
            try:
                progress(len(results), fn.__name__)
            except Exception:  # noqa: BLE001
                pass
        ledger.append("round_result", {"round": rec.get("round_id"),
                                       "status": rec["status"],
                                       "manifest_sha256": rec.get("manifest_sha256")})
        print("[%02d] %-40s %-9s %6.1fs %s"
              % (idx, rec.get("round_id", "?"), rec["status"],
                 rec["elapsed_s"], rec.get("error", "")[:80]), flush=True)

    first_manifest = ""
    if results and results[0].get("dir"):
        first_manifest = os.path.join(results[0]["dir"], "manifest.json")
    demo = _accountability_demo(acct, first_manifest)

    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ)
    env["PYTHONPATH"] = repo
    vrun = subprocess.run([sys.executable, "-m", "qacc.verifier", out_dir],
                          cwd=repo, env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=3600)
    vout = (vrun.stdout or b"").decode("utf-8", "replace")
    verr = (vrun.stderr or b"").decode("utf-8", "replace")
    summary_path = os.path.join(out_dir, "verify", "summary.json")
    vsummary = None
    if os.path.exists(summary_path):
        with open(summary_path, encoding="utf-8") as f:
            vsummary = json.load(f)

    stats = _paired_stats("agentic", "pooled_all", DEV)
    stats_gated = _paired_stats("agentic", "pooled_gated", DEV)
    fresh = B.evaluate(B.METHODS["agentic"], HELDOUT, n_agents=N_AGENTS,
                       budget=BUDGET, clean=3)["metrics"]
    fresh_base = B.evaluate(B.METHODS["pooled_all"], HELDOUT, n_agents=N_AGENTS,
                            budget=BUDGET, clean=3)["metrics"]

    attempted = len([r for r in results])
    completed = len([r for r in results if r["status"] == "completed"])
    verified = vsummary["rounds_verified"] if vsummary else 0
    report = {
        "campaign": "QACC Lab verified research campaign",
        "generated_unix": round(time.time(), 3),
        "out_dir": out_dir,
        "live_models": live,
        "models": gw.describe(),
        "gateway_calls": {"total": gw.calls, "live": gw.live_calls,
                          "stub": gw.stub_calls},
        "counts": {"rounds_attempted": attempted,
                   "rounds_completed": completed,
                   "rounds_independently_verified": verified},
        "verifier": {"exit_status": vrun.returncode, "stdout": vout[-2000:],
                     "stderr": verr[-1000:],
                     "summary_sha256": (vsummary or {}).get("summary_sha256"),
                     "failed": (vsummary or {}).get("failed", [])},
        "rounds": results,
        "accountability": demo,
        "accountability_summary": acct.summary(),
        "headline_comparison": stats,
        "gated_control_comparison": stats_gated,
        "fresh_regime_check": {
            "seeds": len(HELDOUT), "clean_agents": 3,
            "agentic": {"success_rate": fresh["success_rate"],
                        "mean_pairs": fresh["mean_pairs"]},
            "pooled_all": {"success_rate": fresh_base["success_rate"],
                           "mean_pairs": fresh_base["mean_pairs"]}},
    }
    with open(os.path.join(out_dir, "report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, sort_keys=True)
    return report


def main(argv: list[str]) -> int:
    out = argv[1] if len(argv) > 1 else os.path.join("campaigns", "run")
    live = "--no-live" not in argv
    only = None
    for a in argv:
        if a.startswith("--only="):
            only = [int(x) for x in a.split("=", 1)[1].split(",")]
    rep = run(out, live=live, only=only)
    print(json.dumps(rep["counts"], indent=2))
    print("report:", os.path.join(out, "report.json"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
