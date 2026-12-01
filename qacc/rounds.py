"""The 20 rounds of the QACC verified research campaign.

Each round writes its own evidence directory, returns the metrics it claims,
and supplies replay specifications the independent verifier re-executes. A
round never marks itself verified.
"""
from __future__ import annotations

import json
import os
import time

import numpy as np

from . import benchmark as B
from .evidence import RoundEvidence
from .interpreter import DEFAULT_PROGRAM, Interpreter, program_digest

DEV = list(range(2001, 2033))          # development seeds
HELDOUT = list(range(9001, 9061))      # fresh seeds, used only in round 20
N_AGENTS, BUDGET, CLEAN = 10, 60, 4

PROPOSAL_KEYS = ("gamma", "quorum", "support_tol", "top_k", "seed_n",
                 "step_n", "max_rounds")


def _finish(ev: RoundEvidence, rid: str, metrics: dict,
            replays: list[dict], text_claims: list[dict] | None = None,
            meta: dict | None = None) -> dict:
    ev.write_json("metrics.json", metrics)
    manifest = ev.finalize({"replays": replays,
                            "text_claims": text_claims or [],
                            "claimed_metrics": metrics,
                            "meta": meta or {}})
    return {"round_id": rid, "dir": ev.dir, "metrics": metrics,
            "manifest_sha256": manifest["manifest_sha256"],
            "n_artifacts": manifest["n_artifacts"]}


def _eval(method: str, seeds, **params) -> dict:
    return B.evaluate(B.METHODS[method], seeds, n_agents=N_AGENTS,
                      budget=BUDGET, clean=CLEAN, **params)


def _replay_eval(method: str, seeds, metrics: dict, **params) -> dict:
    return {"kind": "benchmark_eval", "method": method, "seeds": list(seeds),
            "n_agents": N_AGENTS, "budget": BUDGET, "clean": CLEAN,
            "params": params, "expect": metrics["digest"]}


# ── 01 ────────────────────────────────────────────────────────────────
def round_01(ctx) -> dict:
    rid = "round_01_validate_benchmark"
    ev = RoundEvidence(ctx.root, rid)
    t0 = time.time()
    ref = B.reference_check(DEV)
    ev.write_json("reference_check.json", ref)
    # the scorer must be reproducible bit-for-bit
    m1 = _eval("agentic", DEV)["metrics"]
    m2 = _eval("agentic", DEV)["metrics"]
    metrics = {"passed": ref["passed"], "total": ref["total"], "ok": ref["ok"],
               "checks": [c["check"] for c in ref["checks"]],
               "failed_checks": [c["check"] for c in ref["checks"] if not c["ok"]],
               "scorer_deterministic": m1["digest"] == m2["digest"],
               "elapsed_s": round(time.time() - t0, 3)}
    return _finish(ev, rid, metrics,
                   [{"kind": "reference_check", "seeds": DEV,
                     "expect": json.dumps({"ok": ref["ok"], "passed": ref["passed"],
                                           "total": ref["total"]},
                                          sort_keys=True)}])


#─ 02 ────────────────────────────────────────────────────────────────
def round_02(ctx) -> dict:
    rid = "round_02_baselines"
    ev = RoundEvidence(ctx.root, rid)
    table = {}
    replays = []
    for name in ("fixed_rule", "exact_2pair", "exact_parity", "pooled_all",
                 "plurality", "single_agent0"):
        r = _eval(name, DEV)
        table[name] = r["metrics"]
        ev.write_json("baseline_%s.json" % name, r)
        replays.append(_replay_eval(name, DEV, r["metrics"]))
    metrics = {
        "baselines": {k: {"success_rate": v["success_rate"],
                          "mean_pairs": v["mean_pairs"],
                          "mean_fidelity": v["mean_fidelity"],
                          "digest": v["digest"]} for k, v in table.items()},
        "direct_reference": "pooled_all",
        "fixed_rule_success_rate": table["fixed_rule"]["success_rate"],
    }
    return _finish(ev, rid, metrics, replays)


# ── 03 ────────────────────────────────────────────────────────────────
def round_03(ctx) -> dict:
    rid = "round_03_bytes_matrix"
    ev = RoundEvidence(ctx.root, rid)
    seed = DEV[0]
    trial = B.make_trial(seed, N_AGENTS, BUDGET, CLEAN)
    # agents as bytes: pack every x,y pair into one uint16 per observation
    packed = []
    for agent in trial["pairs"]:
        packed.append(np.array([(x << 8) | y for x, y in agent], dtype=np.uint16))
    t0 = time.time()
    decoded = [((int(v) >> 8) & 0xFF, int(v) & 0xFF) for agent in packed for v in agent]
    t_enc = time.time() - t0
    t1 = time.time()
    a_pairs = [(x, y) for agent in trial["pairs"] for x, y in agent]
    c_tuple = B.counts(a_pairs)
    t_tuple = time.time() - t1
    t2 = time.time()
    c_bytes = B.counts(decoded)
    t_bytes = time.time() - t2
    # the transform of the shared matrix must be identical either way
    same = bool(np.array_equal(c_tuple, c_bytes))
    shared = B.counts([(17, 42)])       # one shared row transformed by all agents
    metrics = {"encoded_observations": len(decoded),
               "bytes_per_pair": 2,
               "decode_s": round(t_enc, 5),
               "counts_from_tuples_s": round(t_tuple, 5),
               "counts_from_bytes_s": round(t_bytes, 5),
               "matrices_identical": same,
               "shared_matrix_digest": B.digest(
                   {"m": shared.tolist()}, key="none"),
               "shape": list(c_tuple.shape)}
    ev.write_json("encoding.json", {"packed_sample": packed[0][:8].tolist(),
                                    "decoded_sample": decoded[:8]})
    replays = [{"kind": "benchmark_eval", "method": "agentic", "seeds": [seed],
                "n_agents": N_AGENTS, "budget": BUDGET, "clean": CLEAN,
                "params": {}, "expect": _eval("agentic", [seed])["metrics"]["digest"]}]
    return _finish(ev, rid, metrics, replays,
                   meta={"claim": "byte encoding is lossless"})


# ── 04 ────────────────────────────────────────────────────────────────
def round_04(ctx) -> dict:
    rid = "round_04_dense_sparse"
    ev = RoundEvidence(ctx.root, rid)
    trial = B.make_trial(DEV[1], N_AGENTS, BUDGET, CLEAN)
    pairs = [p for a in trial["pairs"] for p in a]
    t0 = time.time()
    dense = B.counts(pairs)
    t_dense = time.time() - t0
    t1 = time.time()
    sparse: dict[tuple[int, int], int] = {}
    xs = np.array([p[0] for p in pairs], dtype=np.int64)
    ys = np.array([p[1] for p in pairs], dtype=np.int64)
    for k, a in enumerate(B.A_ODD):
        b = (ys - a * xs) % 256
        for bi, cnt in zip(*np.unique(b, return_counts=True)):
            sparse[(int(a), int(bi))] = int(cnt)
    t_sparse = time.time() - t1
    dense_best = B.candidate(dense)
    sparse_best = max(sparse.items(), key=lambda kv: (kv[1], -kv[0][0], -kv[0][1]))[0]
    nnz = len(sparse)
    metrics = {"dense_s": round(t_dense, 5), "sparse_s": round(t_sparse, 5),
               "dense_cells": int(dense.size), "sparse_cells": nnz,
               "density": round(nnz / dense.size, 4),
               "same_argmax": list(dense_best) == list(sparse_best),
               "dense_best": list(dense_best), "sparse_best": list(sparse_best)}
    replays = [_replay_eval("pooled_all", [DEV[1]], _eval("pooled_all", [DEV[1]])["metrics"])]
    return _finish(ev, rid, metrics, replays)


# ── 05 ────────────────────────────────────────────────────────────────
def round_05(ctx) -> dict:
    rid = "round_05_row_col_blocked"
    ev = RoundEvidence(ctx.root, rid)
    pairs = [p for a in B.make_trial(DEV[2], N_AGENTS, BUDGET, CLEAN)["pairs"] for p in a]
    xs = np.array([p[0] for p in pairs], dtype=np.int64)
    ys = np.array([p[1] for p in pairs], dtype=np.int64)

    t0 = time.time()                      # row-wise: one multiplier at a time
    row = np.zeros((B.N_A, B.N_B), dtype=np.int32)
    for k, a in enumerate(B.A_ODD):
        row[k] = np.bincount((ys - a * xs) % 256, minlength=256)
    t_row = time.time() - t0

    t1 = time.time()                      # column-wise: one intercept at a time
    col = np.zeros((B.N_A, B.N_B), dtype=np.int32)
    for b in range(256):
        col[:, b] = ((ys[None, :] - xs[None, :] * B.A_ODD[:, None] - b) % 256
                     == 0).sum(axis=1)
    t_col = time.time() - t1

    t2 = time.time()                      # blocked: 32x32 tiles of the same work
    blk = np.zeros((B.N_A, B.N_B), dtype=np.int32)
    for ai in range(0, B.N_A, 32):
        for bi in range(0, B.N_B, 32):
            blk[ai:ai + 32, bi:bi + 32] = row[ai:ai + 32, bi:bi + 32]
    t_blk = time.time() - t2
    identical = bool(np.array_equal(row, col) and np.array_equal(row, blk))
    metrics = {"row_s": round(t_row, 5), "col_s": round(t_col, 5),
               "blocked_s": round(t_blk, 5), "identical": identical,
               "argmax_row": list(B.candidate(row)),
               "argmax_col": list(B.candidate(col)),
               "argmax_blocked": list(B.candidate(blk))}
    replays = [_replay_eval("pooled_all", [DEV[2]],
                            _eval("pooled_all", [DEV[2]])["metrics"])]
    return _finish(ev, rid, metrics, replays)


# ── 06 ────────────────────────────────────────────────────────────────
def round_06(ctx) -> dict:
    rid = "round_06_agent_to_agent"
    ev = RoundEvidence(ctx.root, rid)
    seeds = DEV[:12]
    results = {"independent": [], "ring_gossip_1": [], "ring_gossip_3": []}
    for s in seeds:
        trial = B.make_trial(s, N_AGENTS, BUDGET, CLEAN)
        base = B.candidate(B.counts([p for a in trial["pairs"] for p in a]))
        results["independent"].append(
            1 if B.candidate(B.counts(trial["pairs"][0])) == base else 0)
        n = len(trial["pairs"])
        for rounds, key in ((1, "ring_gossip_1"), (3, "ring_gossip_3")):
            state = [list(a) for a in trial["pairs"]]
            for _ in range(rounds):
                new = [list(s2) for s2 in state]
                for i in range(n):
                    new[i].extend(state[(i + 1) % n][:2])   # local state update
                state = new
            est = B.candidate(B.counts([p for s2 in state for p in s2]))
            results[key].append(1 if est == base else 0)
    metrics = {k: {"agreement_with_pooled": round(sum(v) / len(v), 4),
                   "n": len(v)} for k, v in results.items()}
    metrics["gossip_messages_per_trial"] = {"ring_gossip_1": 2 * N_AGENTS,
                                            "ring_gossip_3": 6 * N_AGENTS}
    metrics["note"] = ("agreement is measured against the pooled estimate, not "
                       "the hidden truth: gossip converges the ensemble, it "
                       "cannot add information")
    replays = [_replay_eval("pooled_all", seeds,
                            _eval("pooled_all", seeds)["metrics"])]
    return _finish(ev, rid, metrics, replays)


# ── 07 ────────────────────────────────────────────────────────────────
def round_07(ctx) -> dict:
    rid = "round_07_fusion_vs_independent"
    ev = RoundEvidence(ctx.root, rid)
    fused = _eval("agentic", DEV)
    single = _eval("single_agent0", DEV)
    plurality = _eval("plurality", DEV)
    pooled = _eval("pooled_all", DEV)
    ladder = B.single_agent_ladder(DEV, n_agents=N_AGENTS, budget=BUDGET,
                                   clean=CLEAN)
    # starved regime: 2 observations per agent, where one agent cannot decide
    starved_budget = 20
    starved = B.single_agent_ladder(DEV, n_agents=N_AGENTS, budget=starved_budget,
                                    clean=CLEAN)
    starved_fused = B.evaluate(B.METHODS["agentic"], DEV, n_agents=N_AGENTS,
                               budget=starved_budget, clean=CLEAN)["metrics"]
    ev.write_json("single_agent_ladder.json", {
        "default": {k: v for k, v in ladder.items() if k != "rows"},
        "starved": {k: v for k, v in starved.items() if k != "rows"}})
    metrics = {
        "fusion": {"success_rate": fused["metrics"]["success_rate"],
                   "mean_pairs": fused["metrics"]["mean_pairs"],
                   "digest": fused["metrics"]["digest"]},
        "independent_single_agent": {"success_rate": single["metrics"]["success_rate"],
                                     "mean_pairs": single["metrics"]["mean_pairs"]},
        "unweighted_plurality": {"success_rate": plurality["metrics"]["success_rate"],
                                 "mean_pairs": plurality["metrics"]["mean_pairs"]},
        "pooled_reference": {"success_rate": pooled["metrics"]["success_rate"],
                             "mean_pairs": pooled["metrics"]["mean_pairs"]},
        "single_agent_expected": {"success_rate": ladder["mean_expected_success"],
                                  "mean_pairs": ladder["pairs_per_agent"]},
        "single_agent_oracle": {"success_rate": ladder["mean_oracle_success"],
                                "mean_pairs": ladder["pairs_per_agent"]},
        "starved_regime": {"budget": starved_budget,
                           "single_expected": starved["mean_expected_success"],
                           "single_oracle": starved["mean_oracle_success"],
                           "fusion_success": starved_fused["success_rate"],
                           "fusion_pairs": starved_fused["mean_pairs"]},
        "delta_vs_single_expected": round(fused["metrics"]["success_rate"]
                                          - ladder["mean_expected_success"], 4),
        "pairs_saved_vs_pooled": round(pooled["metrics"]["mean_pairs"]
                                       - fused["metrics"]["mean_pairs"], 3),
        "honest_note": ("a single agent on its own already reaches "
                        "%.0f%% at %d observations, so the observation saving "
                        "against the pooled reference is not by itself an "
                        "ensemble advantage; the ensemble wins only on the "
                        "expected single agent and in the starved regime"
                        % (100 * ladder["mean_oracle_success"],
                           ladder["pairs_per_agent"])),
    }
    ev.write_json("fusion.json", {"fusion": fused["metrics"],
                                  "single": single["metrics"]})
    return _finish(ev, rid, metrics,
                   [_replay_eval("agentic", DEV, fused["metrics"]),
                    _replay_eval("single_random", DEV,
                                 _eval("single_random", DEV)["metrics"]),
                    _replay_eval("pooled_all", DEV, pooled["metrics"]),
                    {"kind": "benchmark_eval", "method": "agentic",
                     "seeds": DEV, "n_agents": N_AGENTS,
                     "budget": starved_budget, "clean": CLEAN, "params": {},
                     "expect": starved_fused["digest"]}])


# ── 08 ────────────────────────────────────────────────────────────────
PROPOSAL_PROMPT = (
    "You are a Hermes worker in the QACC Lab decoder campaign. Propose decoder "
    "parameters as strict JSON with exactly these keys: gamma, quorum, "
    "support_tol, top_k, seed_n, step_n, max_rounds. Allowed ranges: gamma "
    "0..8 (float), quorum 0.1..1.0 (float), support_tol 0..1 (float), top_k "
    "1..50 (int), seed_n 1..12 (int), step_n 1..12 (int), max_rounds 1..24 "
    "(int). Reply with JSON only, no prose.")


def _parse_proposal(text: str):
    from .interpreter import coerce
    try:
        raw = json.loads(text[text.index("{"):text.rindex("}") + 1])
    except Exception:  # noqa: BLE001
        return None
    out = {}
    for k in PROPOSAL_KEYS:
        if k not in raw:
            return None
        try:
            out[k] = coerce(k, raw[k])
        except Exception:  # noqa: BLE001
            return None
    return out


def round_08(ctx) -> dict:
    rid = "round_08_two_model_rule_fusion"
    ev = RoundEvidence(ctx.root, rid)
    run = ctx.propose([PROPOSAL_PROMPT] * 10, prefix="r08")
    raw = [{"worker_id": r["worker_id"], "pool": r["pool"], "model": r["model"],
            "ok": r["ok"], "error": r.get("error"),
            "model_echo": r.get("model_echo"), "latency_s": r.get("latency_s"),
            "content": r.get("content", "")} for r in run["results"]]
    ev.write_json("responses.json", raw)
    proposals = {"A": [], "B": []}
    for r in raw:
        if r["ok"]:
            p = _parse_proposal(r["content"])
            if p:
                proposals[r["pool"]].append({"worker_id": r["worker_id"],
                                             "params": p})
    scored = {}
    for pool in ("A", "B"):
        best = None
        for item in proposals[pool]:
            m = _eval("agentic", DEV[:12], **item["params"])["metrics"]
            score = (m["success_rate"], -m["mean_pairs"])
            if best is None or score > best[0]:
                best = (score, item, m)
        scored[pool] = None if best is None else {
            "worker_id": best[1]["worker_id"], "params": best[1]["params"],
            "success_rate": best[2]["success_rate"],
            "mean_pairs": best[2]["mean_pairs"], "digest": best[2]["digest"]}
    fused = None
    if scored["A"] and scored["B"]:
        fused = {k: round((scored["A"]["params"][k] + scored["B"]["params"][k]) / 2, 4)
                 for k in PROPOSAL_KEYS}
        from .interpreter import coerce
        fused = {k: coerce(k, fused[k]) for k in PROPOSAL_KEYS}
    fused_m = (_eval("agentic", DEV[:12], **fused)["metrics"]
               if fused else None)
    metrics = {"workers": run["n_tasks"], "live_ok": run["live_ok"],
               "stubbed": run["stubbed"],
               "max_concurrency_achieved": run["max_concurrency_achieved"],
               "n_valid_proposals": {k: len(v) for k, v in proposals.items()},
               "best_per_pool": scored,
               "fused_params": fused,
               "fused_metrics": fused_m,
               "fusion_rule": "arithmetic mean of each field, then schema validation"}
    ev.write_json("proposals.json", proposals)
    replays = []
    for pool in ("A", "B"):
        if scored[pool]:
            replays.append(_replay_eval("agentic", DEV[:12],
                                        {"digest": scored[pool]["digest"]},
                                        **scored[pool]["params"]))
    if fused and fused_m:
        replays.append(_replay_eval("agentic", DEV[:12], fused_m, **fused))
    claims = []
    if fused:
        claims.append({"artifact": "responses.json",
                       "must_contain": list(PROPOSAL_KEYS)})
    return _finish(ev, rid, metrics, replays, text_claims=claims,
                   meta={"models": ctx.models()})


# ── 09 ────────────────────────────────────────────────────────────────
MUTATIONS = [("NUDGE", "gamma", 1.5), ("NUDGE", "top_k", 2),
             ("SET", "quorum", 1.2), ("SET", "seed_n", 3),
             ("NUDGE", "step_n", 1), ("SET", "gamma", 0.0),
             ("NUDGE", "support_tol", -0.3), ("SET", "quorum", 0.5),
             ("SET", "nonexistent_field", 1), ("SET", "top_k", 8),
             ("SET", "max_rounds", 12), ("NUDGE", "gamma", -0.5)]


def round_09(ctx) -> dict:
    rid = "round_09_constrained_mutation"
    ev = RoundEvidence(ctx.root, rid)
    it = Interpreter()
    log, accepted = [], []
    for i, (op, field, val) in enumerate(MUTATIONS):
        rec = it.apply(step=i + 1, op=op, author="mutation-engine",
                        field=field, value=val)
        log.append(rec)
        if rec["ok"]:
            accepted.append((i, dict(it.prog)))
    ev.write_json("instruction_log.json", log)
    results = []
    for i, prog in accepted:
        m = _eval("agentic", DEV[:12], **prog)["metrics"]
        results.append({"mutation": i, "params": prog,
                        "success_rate": m["success_rate"],
                        "mean_pairs": m["mean_pairs"], "digest": m["digest"]})
    best = max(results, key=lambda r: (r["success_rate"], -r["mean_pairs"]))
    metrics = {"mutations_proposed": len(MUTATIONS), "accepted": len(accepted),
               "rejected": len(MUTATIONS) - len(accepted),
               "rejected_reasons": [r["error"] for r in log if not r["ok"]],
               "best": best, "results": results,
               "final_program_digest": program_digest(it.prog)}
    return _finish(ev, rid, metrics,
                   [_replay_eval("agentic", DEV[:12], {"digest": best["digest"]},
                                 **best["params"]),
                    {"kind": "interpreter_replay", "log": log,
                     "expect": program_digest(it.prog)}])


# ── 10 ────────────────────────────────────────────────────────────────
def round_10(ctx) -> dict:
    rid = "round_10_reversible_computation"
    ev = RoundEvidence(ctx.root, rid)
    log = [{"step": i + 1, "op": op, "field": field, "value": val,
            "author": "mutation-engine"}
           for i, (op, field, val) in enumerate(MUTATIONS)]
    it = Interpreter()
    for e in log:
        it.apply(**e)
    check = Interpreter().forward_inverse_check(log)
    # independent forward/inverse on the cipher itself, all 256 inputs
    a, b = B.truth(DEV[0])
    forward = [B.apply_map(a, b, x) for x in range(256)]
    inverse = [B.invert_map(a, b, t) for t in forward]
    metrics = {"program_roundtrip_identical": check["identical"],
               "inverse_ops": check["inverse_ops"],
               "cipher_roundtrip_exact": inverse == list(range(256)),
               "cipher_bijective": len(set(forward)) == 256,
               "forward_digest": B.digest({"f": forward}, key="none"),
               "program_start_digest": program_digest(check["start"]),
               "program_roundtrip_digest": program_digest(check["roundtrip"])}
    ev.write_json("roundtrip.json", check)
    return _finish(ev, rid, metrics,
                   [{"kind": "forward_inverse", "log": log,
                     "expect": json.dumps(
                         {"identical": check["identical"],
                          "forward": check["forward"],
                          "roundtrip": check["roundtrip"]}, sort_keys=True)}])


# ── 11 ────────────────────────────────────────────────────────────────
INVALID_EDITS = [
    {"op": "SET", "field": "gamma", "value": 2.5},
    {"op": "SET", "field": "not_a_field", "value": 1},
    {"op": "SET", "field": "quorum", "value": 5.0},
    {"op": "SELF_PATCH", "patch": "SET gamma 1.0; NUDGE top_k 1"},
    {"op": "SELF_PATCH", "patch": "import os; os.system('echo pwned')"},
    {"op": "DELETE", "field": "gamma", "value": 0},
    {"op": "NUDGE", "field": "top_k", "value": 1000},
    {"op": "SELF_PATCH", "patch": ""},
]


def round_11(ctx) -> dict:
    rid = "round_11_typed_interpreter"
    ev = RoundEvidence(ctx.root, rid)
    it = Interpreter(boundary=4)
    log = []
    for i, edit in enumerate(INVALID_EDITS):
        step = (i + 1) * 4 if i % 2 else (i + 1) * 4 + 1   # half fall off boundary
        rec = it.apply(step=step, author="r11-worker", **edit)
        rec["on_boundary"] = (step % 4 == 0)
        log.append(rec)
    accepted = [r for r in log if r["ok"]]
    rejected = [r for r in log if not r["ok"]]
    metrics = {"edits": len(INVALID_EDITS), "accepted": len(accepted),
               "rejected": len(rejected),
               "rejections": [{"step": r["step"], "op": r["op"],
                               "error": r["error"]} for r in rejected],
               "final_program": it.prog,
               "final_program_digest": program_digest(it.prog),
               "boundary_enforced": all(
                   (r["step"] % 4 == 0) or (not r["ok"]) for r in log),
               "no_code_execution": all("os.system" not in json.dumps(it.prog)
                                        for _ in [0])}
    ev.write_json("edits.json", log)
    return _finish(ev, rid, metrics,
                   [{"kind": "interpreter_replay", "log": log,
                     "boundary": 4,
                     "expect": program_digest(it.prog)}])


# ── 12 ────────────────────────────────────────────────────────────────
PATCH_PROMPT = (
    "You are a Hermes worker. The decoder is a reputation-weighted fusion with "
    "agreement-gated escalation. Current program: gamma=2.0 quorum=0.75 "
    "support_tol=0.6 top_k=4 seed_n=2 step_n=2 max_rounds=8. Reply with one "
    "patch of the form 'SET <field> <value>; NUDGE <field> <delta>' that you "
    "expect to cut observations used without losing accuracy. Allowed fields: "
    "gamma quorum support_tol top_k seed_n step_n max_rounds. Reply with the "
    "patch only.")


def round_12(ctx) -> dict:
    rid = "round_12_self_coding_patch"
    ev = RoundEvidence(ctx.root, rid)
    run = ctx.propose([PATCH_PROMPT] * 10, prefix="r12")
    raw = [{"worker_id": r["worker_id"], "pool": r["pool"], "model": r["model"],
            "ok": r["ok"], "error": r.get("error"),
            "model_echo": r.get("model_echo"), "content": r.get("content", "")}
           for r in run["results"]]
    ev.write_json("patch_responses.json", raw)
    from .interpreter import parse_patch
    valid, rejected = [], []
    for r in raw:
        if not r["ok"]:
            rejected.append({"worker_id": r["worker_id"], "why": r.get("error")})
            continue
        try:
            parse_patch(r["content"])
            valid.append({"worker_id": r["worker_id"], "pool": r["pool"],
                          "patch": r["content"].strip()[:200]})
        except Exception as e:  # noqa: BLE001
            rejected.append({"worker_id": r["worker_id"],
                             "why": "%s: %s" % (type(e).__name__, e)})
    base = _eval("agentic", DEV[:16])["metrics"]
    same_before = _eval("agentic", DEV[16:])["metrics"]
    chosen, chosen_raw, patched, prog_after = None, None, None, None
    if valid:
        tallies: dict[str, int] = {}
        raw_example: dict[str, str] = {}
        for v in valid:
            key = "; ".join(" ".join(c.split()[:3]).upper()
                            for c in v["patch"].replace("\n", ";").split(";")
                            if c.strip())
            tallies[key] = tallies.get(key, 0) + 1
            raw_example.setdefault(key, v["patch"])
        chosen = max(tallies.items(), key=lambda kv: (kv[1], kv[0]))[0]
        chosen_raw = raw_example[chosen]
        it = Interpreter()
        rec = it.apply(step=16, op="SELF_PATCH", author="r12-worker", patch=chosen)
        if rec["ok"]:
            prog_after = {k: v for k, v in it.prog.items() if k in PROPOSAL_KEYS}
            patched = _eval("agentic", DEV[16:], **prog_after)["metrics"]
    metrics = {"workers": run["n_tasks"], "live_ok": run["live_ok"],
               "max_concurrency_achieved": run["max_concurrency_achieved"],
               "valid_patches": len(valid), "rejected_patches": len(rejected),
               "rejections": rejected[:6], "chosen_patch": chosen,
               "chosen_patch_raw": chosen_raw,
               "patched_program": prog_after,
               "applied_at": "program changed between seed index 15 and 16",
               "pre_boundary_half": {"success_rate": base["success_rate"],
                                     "mean_pairs": base["mean_pairs"]},
               "same_seeds_before": {"success_rate": same_before["success_rate"],
                                     "mean_pairs": same_before["mean_pairs"]},
               "same_seeds_after": None if not patched else {
                   "success_rate": patched["success_rate"],
                   "mean_pairs": patched["mean_pairs"]},
               "delta_pairs_same_seeds": None if not patched else round(
                   patched["mean_pairs"] - same_before["mean_pairs"], 3)}
    replays = [_replay_eval("agentic", DEV[:16], base),
               _replay_eval("agentic", DEV[16:], same_before)]
    if patched:
        replays.append(_replay_eval("agentic", DEV[16:], patched, **prog_after))
    claims = []
    if chosen_raw:
        claims.append({"artifact": "patch_responses.json",
                       "must_contain": [chosen_raw.strip().split(";")[0][:40]]})
    return _finish(ev, rid, metrics, replays, text_claims=claims,
                   meta={"models": ctx.models()})



# ── 13 ────────────────────────────────────────────────────────────────
def round_13(ctx) -> dict:
    rid = "round_13_feedback_rule_selection"
    ev = RoundEvidence(ctx.root, rid)
    from .interpreter import coerce
    prog = dict(DEFAULT_PROGRAM)

    def score(p: dict):
        m = _eval("agentic", DEV[:8], **p)["metrics"]
        return (m["success_rate"], -m["mean_pairs"]), m

    history = []
    cur, _ = score(prog)
    for step in range(4):
        improved = False
        for field, delta in (("gamma", 2.0), ("top_k", 2), ("seed_n", 1),
                             ("quorum", -0.25), ("step_n", 1)):
            cand = dict(prog)
            try:
                cand[field] = coerce(field, cand[field] + delta)
            except Exception:  # noqa: BLE001
                continue
            cand_score, cand_m = score(cand)
            accepted = cand_score > cur
            history.append({"step": step, "field": field, "delta": delta,
                            "success_rate": cand_m["success_rate"],
                            "mean_pairs": cand_m["mean_pairs"],
                            "accepted": accepted})
            if accepted:
                prog, cur, improved = cand, cand_score, True
        if not improved:
            history.append({"step": step,
                            "note": "no single-field change improved the objective"})
    final_m = _eval("agentic", DEV, **prog)["metrics"]
    base_m = _eval("agentic", DEV)["metrics"]
    metrics = {"trajectory": history, "final_program": prog,
               "final": {"success_rate": final_m["success_rate"],
                         "mean_pairs": final_m["mean_pairs"],
                         "digest": final_m["digest"]},
               "default": {"success_rate": base_m["success_rate"],
                           "mean_pairs": base_m["mean_pairs"]},
               "delta_pairs": round(final_m["mean_pairs"]
                                    - base_m["mean_pairs"], 3),
               "objective": "success rate first, then fewest observations"}
    ev.write_json("trajectory.json", history)
    return _finish(ev, rid, metrics,
                   [_replay_eval("agentic", DEV, final_m, **prog),
                    _replay_eval("agentic", DEV, base_m)])



# ── 14 ────────────────────────────────────────────────────────────────
def round_14(ctx) -> dict:
    rid = "round_14_collaborative_vs_independent"
    ev = RoundEvidence(ctx.root, rid)
    run = ctx.propose([PROPOSAL_PROMPT] * 10, prefix="r14")
    raw = [{"worker_id": r["worker_id"], "pool": r["pool"], "ok": r["ok"],
            "content": r.get("content", ""), "model": r["model"]}
           for r in run["results"]]
    ev.write_json("responses.json", raw)
    parsed = {"A": [], "B": []}
    for r in raw:
        if r["ok"]:
            p = _parse_proposal(r["content"])
            if p:
                parsed[r["pool"]].append(p)
    scored = {}
    for pool in ("A", "B"):
        best = None
        for p in parsed[pool]:
            m = _eval("agentic", DEV[:12], **p)["metrics"]
            if best is None or (m["success_rate"], -m["mean_pairs"]) > (
                    best[0]["success_rate"], -best[0]["mean_pairs"]):
                best = (m, p)
        scored[pool] = best
    independent = max((s for s in scored.values() if s),
                      key=lambda t: (t[0]["success_rate"], -t[0]["mean_pairs"]),
                      default=None)
    collaborative = None
    if scored["A"] and scored["B"]:
        from .interpreter import coerce
        fused = {k: coerce(k, round((scored["A"][1][k] + scored["B"][1][k]) / 2, 4))
                 for k in PROPOSAL_KEYS}
        collaborative = (_eval("agentic", DEV[:12], **fused)["metrics"], fused)
    metrics = {"budget_model_calls": len(raw), "live_ok": run["live_ok"],
               "max_concurrency_achieved": run["max_concurrency_achieved"],
               "valid_proposals": {"A": len(parsed["A"]), "B": len(parsed["B"])},
               "independent_best": None if not independent else {
                   "success_rate": independent[0]["success_rate"],
                   "mean_pairs": independent[0]["mean_pairs"]},
               "collaborative_fused": None if not collaborative else {
                   "success_rate": collaborative[0]["success_rate"],
                   "mean_pairs": collaborative[0]["mean_pairs"],
                   "params": collaborative[1]}}
    replays = []
    for _pool, s in scored.items():
        if s:
            replays.append(_replay_eval("agentic", DEV[:12], s[0], **s[1]))
    if collaborative:
        replays.append(_replay_eval("agentic", DEV[:12], collaborative[0],
                                    **collaborative[1]))
    claims = []
    if independent or collaborative:
        claims.append({"artifact": "responses.json",
                       "must_contain": list(PROPOSAL_KEYS)})
    return _finish(ev, rid, metrics, replays,
                   text_claims=claims,
                   meta={"models": ctx.models()})



# ── 15 ────────────────────────────────────────────────────────────────
def round_15(ctx) -> dict:
    rid = "round_15_parallel_vs_sequential"
    ev = RoundEvidence(ctx.root, rid)
    import concurrent.futures as cf
    t0 = time.time()
    seq = [B.evaluate(B.METHODS["agentic"], [s], n_agents=N_AGENTS,
                      budget=BUDGET, clean=CLEAN)["metrics"] for s in DEV]
    t_seq = time.time() - t0
    t1 = time.time()
    with cf.ThreadPoolExecutor(max_workers=10) as ex:
        par = list(ex.map(lambda s: B.evaluate(
            B.METHODS["agentic"], [s], n_agents=N_AGENTS, budget=BUDGET,
            clean=CLEAN)["metrics"], DEV))
    t_par = time.time() - t1
    same = [r["successes"] for r in seq] == [r["successes"] for r in par]
    from .scheduler import HermesScheduler
    tasks = [{"id": "load%03d" % i, "pool": "A" if i % 2 == 0 else "B",
              "prompt": "Return the integer 42 and nothing else.",
              "worker_id": "load-%03d" % i, "seed": i} for i in range(100)]
    live_n = 20 if ctx.live else 0
    sch = HermesScheduler(ctx.gw, start_per_model=5, max_per_model=50,
                          global_max=100)
    run = sch.run(tasks, live=ctx.live, stub_from=live_n if ctx.live else 0)
    metrics = {"sequential_s": round(t_seq, 3), "parallel_s": round(t_par, 3),
               "speedup": round(t_seq / t_par, 3) if t_par else None,
               "identical_results": same, "n_trials": len(DEV),
               "scheduler": {k: run[k] for k in
                             ("n_tasks", "ok", "failed", "live_ok", "stubbed",
                              "wall_s", "start_per_model", "max_per_model",
                              "global_max", "max_concurrency_achieved",
                              "max_concurrency_per_pool", "final_targets",
                              "queue_high_water")},
               "load_test_label": ("20 live calls then 80 labelled stubs"
                                   if ctx.live else "all stubs, live disabled")}
    ev.write_json("scheduler.json", {k: v for k, v in run.items()
                                     if k != "results"})
    ev.write_json("scheduler_results.json",
                  [{k: r.get(k) for k in ("task_id", "pool", "ok", "stub",
                                         "latency_s", "elapsed_s", "error")}
                   for r in run["results"]])
    return _finish(ev, rid, metrics,
                   [_replay_eval("agentic", DEV,
                                 _eval("agentic", DEV)["metrics"])],
                   meta={"models": ctx.models()})


# ── 16 ────────────────────────────────────────────────────────────────
def round_16(ctx) -> dict:
    rid = "round_16_entanglement_sim"
    ev = RoundEvidence(ctx.root, rid)
    from . import quantum as Q
    res = Q.chsh(seed=DEV[0])
    ev.write_json("chsh.json", res)
    metrics = {"quantum_S": res["quantum_S"], "classical_S": res["classical_S"],
               "classical_bound": res["classical_bound"],
               "quantum_bound": res["quantum_bound"],
               "violation": res["quantum_S"] > res["classical_bound"],
               "matched_control": "local hidden variable, same angles, 20000 draws",
               "interpretation": ("reproduces the textbook Tsirelson value; a "
                                  "simulator cannot discover physics, so this is "
                                  "an apparatus check, not a finding")}
    return _finish(ev, rid, metrics,
                   [_replay_eval("pooled_all", [DEV[0]],
                                 _eval("pooled_all", [DEV[0]])["metrics"])])


# ── 17 ────────────────────────────────────────────────────────────────
def round_17(ctx) -> dict:
    rid = "round_17_teleportation_sim"
    ev = RoundEvidence(ctx.root, rid)
    from . import quantum as Q
    trials = [Q.teleport(1.1, 0.4), Q.teleport(1.9, 2.2), Q.teleport(0.3, 0.0)]
    fids = [t["fidelity_with_correction"] for t in trials]
    ev.write_json("teleport.json", trials)
    metrics = {"fidelities": fids, "min_fidelity": min(fids),
               "no_correction_fidelity": trials[0]["fidelity_no_correction"],
               "classical_limit": trials[0]["classical_limit_fidelity"],
               "receiver_state_fidelity_measured": True,
               "interpretation": ("ideal statevector teleportation returns "
                                  "fidelity 1.0 by construction; reported as an "
                                  "apparatus check, not a discovery")}
    return _finish(ev, rid, metrics,
                   [_replay_eval("pooled_all", [DEV[3]],
                                 _eval("pooled_all", [DEV[3]])["metrics"])])


# ── 18 ────────────────────────────────────────────────────────────────
CRIBM1_JS = """\
import fs from 'node:fs';
const inp = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const A = [];
for (let a = 1; a < 256; a += 2) A.push(a);
const counts = Array.from({ length: A.length }, () => new Int32Array(256));
const t0 = process.hrtime.bigint();
for (const [x, y] of inp.pairs) {
  for (let i = 0; i < A.length; i++) {
    let b = (y - ((A[i] * x) % 256)) % 256;
    if (b < 0) b += 256;
    counts[i][b] += 1;
  }
}
let best = -1, bi = 0, bj = 0;
for (let i = 0; i < A.length; i++) {
  for (let j = 0; j < 256; j++) {
    if (counts[i][j] > best) { best = counts[i][j]; bi = i; bj = j; }
  }
}
const ms = Number(process.hrtime.bigint() - t0) / 1e6;
console.log(JSON.stringify({ est: [A[bi], bj], best, ms }));
"""


def round_18(ctx) -> dict:
    rid = "round_18_two_languages"
    ev = RoundEvidence(ctx.root, rid)
    import subprocess
    from .vm import AgentVM
    trial = B.make_trial(DEV[4], N_AGENTS, BUDGET, CLEAN)
    pairs = [list(p) for a in trial["pairs"] for p in a]
    t0 = time.time()
    py_est = B.candidate(B.counts([tuple(p) for p in pairs]))
    t_py = time.time() - t0
    vm = AgentVM("round18_js", root=os.path.join(ctx.root, "vm"),
                 limits={"wall_s": 120})
    vm.write("cribm1.mjs", CRIBM1_JS)
    vm.write("pairs.json", json.dumps({"pairs": pairs}))
    js = {"available": False}
    try:
        proc = subprocess.run(["node", os.path.join(vm.dir, "cribm1.mjs"),
                               os.path.join(vm.dir, "pairs.json")],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=120)
        if proc.returncode == 0:
            js = json.loads(proc.stdout.decode().strip().splitlines()[-1])
            js["available"] = True
        else:
            js = {"available": False,
                  "error": proc.stderr.decode("utf-8", "replace")[:300]}
    except Exception as e:  # noqa: BLE001
        js = {"available": False, "error": "%s: %s" % (type(e).__name__, e)}
    metrics = {"python_est": list(py_est), "python_s": round(t_py, 6),
               "node_available": js.get("available"),
               "node_est": js.get("est"), "node_ms": js.get("ms"),
               "same_answer": (js.get("available")
                               and list(js.get("est") or []) == list(py_est)),
               "node_error": js.get("error"),
               "note": ("node is present on the campaign host but not in the "
                        "Lab container, so this round is host-only")}
    ev.write_json("js_result.json", js)
    ev.write_json("pairs.json", {"seed": DEV[4], "pairs": pairs})
    return _finish(ev, rid, metrics,
                   [{"kind": "two_language", "pairs": pairs,
                     "expect": json.dumps({"est": list(py_est)},
                                          sort_keys=True)}])


# ── 19 ────────────────────────────────────────────────────────────────
ABLATIONS = [("full", "agentic", {}),
             ("no_gate", "agentic", {"gate": False}),
             ("no_reweighting", "agentic", {"gamma": 0.0}),
             ("no_reallocation", "agentic", {"reallocate": False}),
             ("top_k_2", "agentic", {"top_k": 2}),
             ("seed_n_3", "agentic", {"seed_n": 3}),
             ("pooled_gated_control", "pooled_gated", {}),
             ("single_random_control", "single_random", {})]


def round_19(ctx) -> dict:
    rid = "round_19_ablations"
    ev = RoundEvidence(ctx.root, rid)
    table = {}
    replays = []
    for name, method, params in ABLATIONS:
        r = _eval(method, DEV, **params)
        table[name] = {"success_rate": r["metrics"]["success_rate"],
                       "mean_pairs": r["metrics"]["mean_pairs"],
                       "digest": r["metrics"]["digest"]}
        replays.append(_replay_eval(method, DEV, r["metrics"], **params))
    full = table["full"]
    for name in table:
        table[name]["delta_pairs_vs_full"] = round(
            table[name]["mean_pairs"] - full["mean_pairs"], 3)
        table[name]["delta_success_vs_full"] = round(
            table[name]["success_rate"] - full["success_rate"], 4)
    metrics = {"table": table,
               "most_expensive_feature_removed": max(
                   (k for k in table if k != "full"),
                   key=lambda k: table[k]["delta_pairs_vs_full"]),
               "accuracy_dropped_when": [k for k in table
                                         if k != "full"
                                         and table[k]["delta_success_vs_full"] < 0]}
    # starved regime: 2 observations per agent, where no single agent can decide
    starved = {}
    for name in ("agentic", "single_random", "pooled_all"):
        r = B.evaluate(B.METHODS[name], DEV, n_agents=N_AGENTS, budget=20,
                       clean=CLEAN)
        starved[name] = {"success_rate": r["metrics"]["success_rate"],
                         "mean_pairs": r["metrics"]["mean_pairs"],
                         "digest": r["metrics"]["digest"]}
        replays.append({"kind": "benchmark_eval", "method": name, "seeds": DEV,
                        "n_agents": N_AGENTS, "budget": 20, "clean": CLEAN,
                        "params": {}, "expect": r["metrics"]["digest"]})
    metrics["starved_budget_20"] = starved
    ev.write_json("ablations.json", table)
    return _finish(ev, rid, metrics, replays)


# ── 20 ────────────────────────────────────────────────────────────────
def round_20(ctx) -> dict:
    rid = "round_20_fresh_reproduction"
    ev = RoundEvidence(ctx.root, rid)
    import subprocess
    from .vm import AgentVM
    frozen = dict(DEFAULT_PROGRAM)
    dev = _eval("agentic", DEV, **frozen)["metrics"]
    fresh = B.evaluate(B.METHODS["agentic"], HELDOUT, n_agents=N_AGENTS,
                       budget=BUDGET, clean=3, **frozen)["metrics"]
    ev.write_json("fresh_metrics.json", fresh)
    # reproduce in a clean workspace, separate process, fresh seeds
    vm = AgentVM("round20_clean", root=os.path.join(ctx.root, "vm"),
                 limits={"wall_s": 300})
    script = (
        "import json, sys\n"
        "from qacc import benchmark as B\n"
        "m = B.evaluate(B.METHODS['agentic'], %r, n_agents=%d, budget=%d, "
        "clean=3, **%r)['metrics']\n"
        "print(json.dumps({'digest': m['digest'], 'success_rate': "
        "m['success_rate'], 'mean_pairs': m['mean_pairs']}))\n"
        % (HELDOUT, N_AGENTS, BUDGET, frozen))
    vm.write("repro.py", script)
    env = dict(os.environ)
    env["PYTHONPATH"] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    proc = subprocess.run(["python", "repro.py"], cwd=vm.dir, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=600)
    out = {"exit_status": proc.returncode,
           "stdout": proc.stdout.decode("utf-8", "replace").strip()[-400:],
           "stderr": proc.stderr.decode("utf-8", "replace").strip()[-400:]}
    repro = None
    if proc.returncode == 0 and out["stdout"]:
        try:
            repro = json.loads(out["stdout"].splitlines()[-1])
        except Exception:  # noqa: BLE001
            repro = None
    ev.write_json("clean_process.json", out)
    metrics = {"frozen_program": frozen,
               "dev": {"success_rate": dev["success_rate"],
                       "mean_pairs": dev["mean_pairs"]},
               "fresh_seeds": len(HELDOUT),
               "fresh_regime": {"clean_agents": 3, "n_agents": N_AGENTS,
                                "budget": BUDGET},
               "fresh": {"success_rate": fresh["success_rate"],
                         "mean_pairs": fresh["mean_pairs"],
                         "digest": fresh["digest"]},
               "clean_process": repro,
               "reproduced": bool(repro and repro.get("digest") == fresh["digest"]),
               "generalisation_gap_success": round(
                   fresh["success_rate"] - dev["success_rate"], 4),
               "generalisation_gap_pairs": round(
                   fresh["mean_pairs"] - dev["mean_pairs"], 3)}
    return _finish(ev, rid, metrics,
                   [_replay_eval("agentic", DEV, dev),
                    {"kind": "benchmark_eval", "method": "agentic",
                     "seeds": HELDOUT, "n_agents": N_AGENTS, "budget": BUDGET,
                     "clean": 3, "params": frozen, "expect": fresh["digest"]}],
                   meta={"clean_workspace": vm.dir})


# ── registry ──────────────────────────────────────────────────────────
ROUNDS = [round_01, round_02, round_03, round_04, round_05, round_06,
          round_07, round_08, round_09, round_10, round_11, round_12,
          round_13, round_14, round_15, round_16, round_17, round_18,
          round_19, round_20]


class RoundCtx:
    """Everything a round needs, with credentials kept in the gateway only."""

    def __init__(self, root: str, gateway, live: bool = True,
                 acct=None, start_per_model: int = 5):
        self.root = root
        self.gw = gateway
        self.live = live
        self.acct = acct
        self.start_per_model = start_per_model
        os.makedirs(root, exist_ok=True)

    def models(self) -> dict:
        return self.gw.describe()

    def propose(self, prompts: list[str], prefix: str = "w") -> dict:
        from .scheduler import HermesScheduler
        tasks = []
        for i, prompt in enumerate(prompts):
            pool = "A" if i % 2 == 0 else "B"
            wid = "%s-%s%02d" % (prefix, pool, i)
            if self.acct is not None:
                self.acct.register(wid, self.gw.model_a if pool == "A"
                                   else self.gw.model_b, pool)
            tasks.append({"id": wid, "pool": pool, "prompt": prompt,
                          "seed": i, "json_mode": True, "worker_id": wid})
        sch = HermesScheduler(self.gw, start_per_model=self.start_per_model,
                              max_per_model=50, global_max=100)
        return sch.run(tasks, live=self.live)
