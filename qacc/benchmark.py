"""CRIBM-1 — Cybernetic Rule Induction on Byte Matrices.

The invented benchmark
----------------------
Ground truth for a trial is a hidden affine bijection on the byte ring

    M(x) = (a*x + b) mod 256 ,   a odd  (so gcd(a,256)=1 and M is a bijection)

Each of K Hermes agents observes its own set of (x, y) pairs, where y is
corrupted with the agent's own replacement probability p_i: with probability
p_i the reported byte is replaced by a uniform byte. The ensemble must identify
(a, b).

Why the problem is honest work rather than a toy
-----------------------------------------------
* The estimator must be robust to *heterogeneous* agent reliability: a
  plurality vote of per-agent argmax is dominated by noisy agents, while a
  reputation-weighted fusion is not.
* The full observation budget is expensive. A policy that stops as soon as
  independent agents agree reaches the same accuracy for far fewer
  observations, which is a cost result the pooled maximum-likelihood reference
  cannot express: pooling is defined as consuming everything.

Everything here is a pure deterministic function of the trial seed, so any
result can be replayed without calling a model.
"""
from __future__ import annotations

import random

import numpy as np

A_ODD = np.arange(1, 256, 2)          # 128 invertible multipliers
N_A = len(A_ODD)                     # 128
N_B = 256
N_CAND = N_A * N_B                   # 32768 candidate maps
PROBE_N = 64


# ── primitives ────────────────────────────────────────────────────────
def truth(seed: int) -> tuple[int, int]:
    r = random.Random("truth|%d" % seed)
    return int(r.randrange(1, 256, 2)), int(r.randrange(256))


def apply_map(a: int, b: int, x: int) -> int:
    return (a * x + b) & 0xFF


def invert_map(a: int, b: int, t: int) -> int:
    return (pow(int(a) % 256, -1, 256) * (int(t) - int(b))) & 0xFF


def is_bijection(a: int) -> bool:
    return int(a) % 2 == 1


def probes(seed: int, n: int = PROBE_N) -> list[int]:
    r = random.Random("probe|%d" % seed)
    return [r.randrange(256) for _ in range(n)]


def agent_assignment(seed: int, n_agents: int = 10, clean: int = 4) -> list[int]:
    """Which agents are reliable. Shuffled, so index order never encodes
    reliability -- a method cannot win merely by preferring low indices."""
    idx = list(range(n_agents))
    random.Random("assign|%d|%d" % (seed, n_agents)).shuffle(idx)
    return sorted(idx[:clean])


def noise_profile(seed: int, n_agents: int = 10, clean: int = 4) -> list[float]:
    """Deterministic per-agent replacement probability."""
    r = random.Random("noise|%d|%d" % (seed, n_agents))
    ps = [round(r.uniform(0.22, 0.40), 4) for _ in range(n_agents)]
    for i in agent_assignment(seed, n_agents, clean):
        ps[i] = round(r.uniform(0.01, 0.08), 4)
    return ps


def fake_truth(seed: int, agent: int) -> tuple[int, int]:
    """A self-consistent decoy map owned by one agent."""
    r = random.Random("fake|%d|%d" % (seed, agent))
    while True:
        a = int(r.randrange(1, 256, 2))
        b = int(r.randrange(256))
        if (a, b) != truth(seed):
            return a, b


def make_trial(seed: int, n_agents: int = 10, budget: int = 60,
               clean: int = 4, mode: str = "noise") -> dict:
    a, b = truth(seed)
    ps = noise_profile(seed, n_agents, clean)
    clean_set = set(agent_assignment(seed, n_agents, clean))
    per = max(2, budget // n_agents)
    pairs = []
    for i in range(n_agents):
        r = random.Random("pairs|%d|%d" % (seed, i))
        rows = []
        byzantine = (mode == "byzantine" and i not in clean_set)
        if byzantine:
            fa, fb = fake_truth(seed, i)   # every adversary invents its own map
        for _ in range(per):
            x = r.randrange(256)
            if byzantine:
                y = apply_map(fa, fb, x)
            else:
                y = apply_map(a, b, x)
                if r.random() < ps[i]:
                    y = r.randrange(256)
            rows.append((x, y))
        pairs.append(rows)
    return {"seed": seed, "truth": [a, b], "noise": ps, "pairs": pairs,
            "budget": per * n_agents, "n_agents": n_agents,
            "mode": mode, "clean": clean,
            "fake_maps": [list(fake_truth(seed, i)) for i in range(clean, n_agents)]
                          if mode == "byzantine" else []}


# ── decoding ──────────────────────────────────────────────────────────
def counts(pairs) -> np.ndarray:
    """(128,256) match-count matrix: counts[i,j] = #pairs consistent with
    a=A_ODD[i], b=j."""
    c = np.zeros((N_A, N_B), dtype=np.int32)
    if not len(pairs):
        return c
    X = np.array([p[0] for p in pairs], dtype=np.int64)
    Y = np.array([p[1] for p in pairs], dtype=np.int64)
    bidx = (Y[:, None] - A_ODD[None, :] * X[:, None]) % 256  # (n,128)
    for k in range(N_A):
        c[k] = np.bincount(bidx[:, k], minlength=N_B)
    return c


def candidate(c: np.ndarray) -> tuple[int, int]:
    """Argmax with a deterministic tie-break: lowest a, then lowest b."""
    flat = int(np.argmax(c))
    ai, bi = divmod(flat, N_B)
    return int(A_ODD[ai]), int(bi)


def fidelity(est: tuple[int, int], tru: tuple[int, int], seed: int) -> float:
    xs = probes(seed)
    a, b = est
    if not is_bijection(a):
        return 0.0
    ok = sum(1 for x in xs
             if invert_map(a, b, apply_map(*tru, x)) == x)
    return round(ok / len(xs), 4)


def score(est: tuple[int, int], trial: dict) -> dict:
    tru = (trial["truth"][0], trial["truth"][1])
    return {"success": 1 if tuple(est) == tru else 0,
            "fidelity": fidelity(est, tru, trial["seed"]),
            "est": list(est), "truth": list(tru)}


# ── methods ───────────────────────────────────────────────────────────
def m_fixed_rule(trial: dict, **kw) -> dict:
    """The rule the lab shipped before this campaign: a constant affine guess."""
    return {"est": (5, 59), "pairs_used": 0, "log": ["constant map a=5 b=59"]}


def m_exact_2pair(trial: dict, **kw) -> dict:
    """Direct reference: solve exactly from two observations of one agent."""
    pairs = trial["pairs"][0][:2]
    return {"est": candidate(counts(pairs)), "pairs_used": len(pairs),
            "log": ["intersect 2 pairs of agent 0"]}


def m_pooled_all(trial: dict, **kw) -> dict:
    """Reference MLE: one match-count matrix over every observation."""
    allp = [p for agent in trial["pairs"] for p in agent]
    return {"est": candidate(counts(allp)), "pairs_used": len(allp),
            "log": ["pooled match-count over all agents"]}


def m_exact_parity(trial: dict, **kw) -> dict:
    """Corrected direct reference: extend the prefix until the gcd law
    guarantees a unique multiplier (gcd of the x-differences equals 1)."""
    from math import gcd
    pairs = trial["pairs"][0]
    g = 256
    k = 1
    for k in range(1, len(pairs) + 1):
        if k >= 2:
            g = gcd(g, abs(pairs[k - 1][0] - pairs[0][0]))
        if k >= 2 and g == 1:
            break
    used = pairs[:k]
    return {"est": candidate(counts(used)), "pairs_used": len(used),
            "log": ["prefix=%d gcd=%d" % (len(used), g)]}


def single_agent_ladder(seeds, n_agents: int = 10, budget: int = 60,
                        clean: int = 4) -> dict:
    """How well does ONE agent do? The honest baseline for any ensemble.

    `expected` is the accuracy of picking an agent uniformly at random, so it is
    what a lab gets when it does not know which worker to trust. `oracle` is
    best-of-all-agents chosen with hindsight and is not achievable.
    """
    rows = []
    for s in seeds:
        trial = make_trial(s, n_agents, budget, clean)
        tru = (trial["truth"][0], trial["truth"][1])
        per = [1 if candidate(counts(agent)) == tru else 0
               for agent in trial["pairs"]]
        rows.append({"seed": s, "per_agent": per,
                     "expected": sum(per) / len(per), "oracle": max(per),
                     "per_agent_pairs": len(trial["pairs"][0])})
    n = len(rows) or 1
    return {"n_trials": len(rows),
            "mean_expected_success": round(sum(r["expected"] for r in rows) / n, 4),
            "mean_oracle_success": round(sum(r["oracle"] for r in rows) / n, 4),
            "pairs_per_agent": rows[0]["per_agent_pairs"] if rows else 0,
            "rows": rows}


def m_single_random(trial: dict, **kw) -> dict:
    """One agent, chosen deterministically without knowing its reliability."""
    n = len(trial["pairs"])
    idx = (trial["seed"] * 37) % n
    pairs = trial["pairs"][idx]
    return {"est": candidate(counts(pairs)), "pairs_used": len(pairs),
            "log": ["single agent %d chosen blindly" % idx]}


def m_plurality(trial: dict, **kw) -> dict:
    """One vote per agent, unweighted: the naive ensemble."""
    votes = [candidate(counts(agent)) for agent in trial["pairs"]]
    tally: dict[tuple[int, int], int] = {}
    for v in votes:
        tally[v] = tally.get(v, 0) + 1
    best = max(tally.items(), key=lambda kv: (kv[1], -kv[0][0], -kv[0][1]))
    return {"est": best[0], "pairs_used": sum(len(a) for a in trial["pairs"]),
            "log": ["unweighted plurality", "votes=%d distinct=%d"
                    % (len(votes), len(tally))]}


def m_single_agent(trial: dict, agent: int = 0, **kw) -> dict:
    """Control for fusion: the best-informed single agent working alone."""
    pairs = trial["pairs"][agent]
    return {"est": candidate(counts(pairs)), "pairs_used": len(pairs),
            "log": ["single agent %d" % agent]}


def m_pooled_gated(trial: dict, seed_n: int = 2, step_n: int = 2,
                   quorum: float = 0.75, max_rounds: int = 8, **kw) -> dict:
    """Control that isolates *reputation weighting* from *early stopping*:
    identical agreement gate, identical observation schedule, but the budget
    is spread evenly over agents and the decoder is plain pooling."""
    agents = trial["pairs"]
    n = len(agents)
    used = [list(agent[:seed_n]) for agent in agents]
    spent = sum(len(u) for u in used)
    est = None
    log = []
    for rnd in range(max_rounds):
        est_new = candidate(counts([p for u in used for p in u]))
        votes = [candidate(counts(u)) for u in used if u]
        agree = sum(1 for v in votes if v == est_new)
        stable = (est is not None and est_new == est)
        est = est_new
        log.append("r%d est=%s agree=%d/%d spent=%d"
                   % (rnd, est, agree, len(votes), spent))
        if stable and votes and agree / len(votes) >= quorum:
            log.append("gate closed: consensus with quorum")
            break
        for i in range(n):
            take = min(step_n, len(agents[i]) - len(used[i]))
            if take > 0:
                used[i].extend(agents[i][len(used[i]):len(used[i]) + take])
                spent += take
        if all(len(used[i]) == len(agents[i]) for i in range(n)):
            log.append("budget exhausted")
            break
    return {"est": est, "pairs_used": spent, "log": log}


def m_agentic(trial: dict, seed_n: int = 2, step_n: int = 2, gamma: float = 2.0,
              quorum: float = 0.75, support_tol: float = 0.6,
              max_rounds: int = 8, top_k: int = 4, gate: bool = True,
              reallocate: bool = True, **kw) -> dict:
    """Reputation-weighted fusion with agreement-gated escalation.

    Cybernetic loop: the current candidate's support inside each agent's own
    evidence is the measured error signal; it reweights the agents, and the
    reweighted consensus decides where to spend the next observations.
    """
    agents = trial["pairs"]
    n = len(agents)
    used = [list(agent[:seed_n]) for agent in agents]
    spent = sum(len(u) for u in used)
    w = [1.0] * n
    est = None
    log = []
    for rnd in range(max_rounds):
        mats = [counts(u) for u in used]
        norm = np.zeros((N_A, N_B), dtype=np.float64)
        for i, m in enumerate(mats):
            peak = float(m.max()) or 1.0
            if len(used[i]):
                norm += w[i] * (m.astype(np.float64) / peak)
        est_new = candidate(norm)
        ai = int(np.searchsorted(A_ODD, est_new[0]))
        support = [float(mats[i][ai, est_new[1]]) / (float(mats[i].max()) or 1.0)
                   if len(used[i]) else 0.0 for i in range(n)]
        agree = sum(1 for i in range(n)
                    if len(used[i]) and support[i] >= support_tol)
        stable = (est is not None and est_new == est)
        est = est_new
        log.append("r%d est=%s agree=%d/%d spent=%d" % (rnd, est, agree, n, spent))
        # measured error -> new reputation weights
        w = [max(1e-3, s) ** gamma for s in support]
        if gate and stable and agree / n >= quorum:
            log.append("gate closed: consensus with quorum")
            break
        if not reallocate or rnd == max_rounds - 1:
            continue
        order = sorted(range(n), key=lambda i: (-support[i], i))[:top_k]
        for i in order:
            room = len(agents[i]) - len(used[i])
            take = min(step_n, room)
            if take > 0:
                used[i].extend(agents[i][len(used[i]):len(used[i]) + take])
                spent += take
        if all(len(used[i]) == len(agents[i]) for i in range(n)):
            est = candidate(counts([p for u in used for p in u]))
            log.append("budget exhausted")
            break
    if not gate:  # ablation: always consume the full budget
        allp = [p for agent in agents for p in agent]
        est = candidate(counts(allp))
        spent = len(allp)
        log.append("no-gate ablation consumed full budget")
    return {"est": est, "pairs_used": spent, "log": log}


# ── evaluation ────────────────────────────────────────────────────────
METHODS = {
    "fixed_rule": m_fixed_rule,
    "exact_2pair": m_exact_2pair,
    "exact_parity": m_exact_parity,
    "pooled_all": m_pooled_all,
    "pooled_gated": m_pooled_gated,
    "plurality": m_plurality,
    "single_agent0": lambda t, **k: m_single_agent(t, agent=0, **k),
    "single_random": m_single_random,
    "agentic": m_agentic,
}


def canonical(obj) -> str:
    import json
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def digest(obj, key: str = "digest") -> str:
    import hashlib
    import json
    body = dict(obj)
    body.pop(key, None)
    return hashlib.sha256(json.dumps(body, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def evaluate(method, seeds, n_agents: int = 10, budget: int = 60,
             clean: int = 4, mode: str = "noise", **params) -> dict:
    """Run one method over a seed set. Pure function of (seeds, params)."""
    recs = []
    for s in seeds:
        trial = make_trial(s, n_agents, budget, clean, mode)
        out = method(trial, **params)
        sc = score(out["est"], trial)
        recs.append({"seed": s, "est": list(out["est"]),
                     "pairs_used": int(out["pairs_used"]),
                     "success": sc["success"], "fidelity": sc["fidelity"],
                     "truth": sc["truth"], "log": out["log"]})
    n = len(recs) or 1
    metrics = {
        "n_trials": len(recs),
        "successes": sum(r["success"] for r in recs),
        "success_rate": round(sum(r["success"] for r in recs) / n, 4),
        "mean_pairs": round(sum(r["pairs_used"] for r in recs) / n, 3),
        "mean_fidelity": round(sum(r["fidelity"] for r in recs) / n, 4),
        "pairs_list": [r["pairs_used"] for r in recs],
        "est_list": [r["est"] for r in recs],
    }
    metrics["digest"] = digest(metrics)
    return {"metrics": metrics, "records": recs}


def reference_check(seeds) -> dict:
    """Round 01: validate the benchmark, scorer and reference outputs against
    properties that must hold independently of any implementation choice."""
    checks = []

    def add(name, ok, detail):
        checks.append({"check": name, "ok": bool(ok), "detail": str(detail)})

    # 1. M is a bijection on the byte ring for every odd multiplier.
    bad = [a for a in range(1, 256, 2)
           if len({apply_map(a, 7, x) for x in range(256)}) != 256]
    add("bijection_all_odd_multipliers", not bad, "failures=%s" % bad[:5])

    # 2. forward then inverse is the identity on all 256 inputs.
    errs = 0
    for a in range(1, 256, 2):
        for b in (0, 1, 59, 128, 255):
            errs += sum(1 for x in range(256)
                        if invert_map(a, b, apply_map(a, b, x)) != x)
    add("inverse_roundtrip", errs == 0, "errors=%d" % errs)

    # 3. even multipliers are correctly rejected as non-invertible.
    add("even_multiplier_rejected", not is_bijection(4) and is_bijection(5), "ok")

    # 4. one noiseless pair leaves exactly 128 consistent candidates.
    for s in seeds[:3]:
        a, b = truth(s)
        c = counts([(17, apply_map(a, b, 17))])
        n_best = int((c == c.max()).sum())
        add("single_pair_leaves_128_seed%s" % s, n_best == 128, "consistent=%d" % n_best)

    # 5. THE CANDIDATE COUNT OBEYS THE GCD LAW.
    # With noiseless pairs the survivors form one affine class: the number of
    # consistent multipliers is gcd(x2-x1, x3-x1, ..., 256). Two pairs are
    # therefore enough only when the x-difference is odd; an even difference
    # leaves gcd(dx,256) candidates and the naive 2-pair solve is wrong half
    # the time. This is a property of the benchmark, and it is why the direct
    # reference must not be a bare 2-pair solve.
    from math import gcd
    law_ok = True
    unique2 = 0
    total = 0
    for s in seeds:
        a, b = truth(s)
        xs = probes(s, 3)
        rows = [(x, apply_map(a, b, x)) for x in xs]
        c2 = counts(rows[:2])
        n2 = int((c2 == c2.max()).sum())
        pred2 = gcd(abs(xs[1] - xs[0]), 256)
        c3 = counts(rows)
        n3 = int((c3 == c3.max()).sum())
        pred3 = gcd(gcd(abs(xs[1] - xs[0]), abs(xs[2] - xs[0])), 256)
        law_ok = law_ok and (n2 == pred2) and (n3 == pred3)
        if pred3 == 1:
            total += 1
            unique2 += 1 if candidate(c3) == (a, b) else 0
    add("candidate_count_obeys_gcd_law", law_ok,
        "survivors == gcd(sum of x-differences, 256) for all seeds")
    add("three_pairs_unique_when_gcd_is_1", unique2 == total,
        "%d/%d seeds uniquely identified" % (unique2, total))

    # 6. six noiseless pairs always pin the map exactly.
    ok6 = True
    for s in seeds:
        a, b = truth(s)
        rows = [(x, apply_map(a, b, x)) for x in probes(s, 6)]
        if candidate(counts(rows)) != (a, b):
            ok6 = False
    add("six_pairs_identify_map", ok6, "seeds=%d" % len(seeds))

    # 6. the scorer is decisive: a wrong candidate scores strictly lower.
    s = seeds[0]
    a, b = truth(s)
    fid_right = fidelity((a, b), (a, b), s)
    fid_wrong = fidelity(((a + 2) % 256 or 3, (b + 1) % 256), (a, b), s)
    add("scorer_separates_right_from_wrong", fid_right == 1.0 and fid_wrong < 1.0,
        "right=%s wrong=%s" % (fid_right, fid_wrong))

    # 7. determinism: identical inputs give an identical digest.
    d1 = evaluate(m_agentic, seeds)["metrics"]["digest"]
    d2 = evaluate(m_agentic, seeds)["metrics"]["digest"]
    add("evaluation_is_deterministic", d1 == d2, "digest=%s" % d1[:16])

    # 8. the fixed constant rule is not secretly correct.
    hits = sum(1 for s in seeds if tuple([5, 59]) == tuple(truth(s)))
    add("fixed_rule_is_not_the_truth", hits == 0, "hits=%d" % hits)

    return {"passed": sum(1 for c in checks if c["ok"]), "total": len(checks),
            "ok": all(c["ok"] for c in checks), "checks": checks}

