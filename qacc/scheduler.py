"""Two-pool Hermes scheduler with measured concurrency.

Starts at `start_per_model` workers on each model, ramps while the queue is
non-empty and nothing is failing, and never exceeds `max_per_model` per pool or
`global_max` in total. Work that cannot be dispatched is queued, and the highest
concurrency actually reached is measured rather than assumed. Stubbed calls
(used only for load tests beyond the live endpoint) are labelled as stubs.
"""
from __future__ import annotations

import threading
import time
from collections import deque


class HermesScheduler:
    def __init__(self, gateway, start_per_model: int = 5,
                 max_per_model: int = 50, global_max: int = 100,
                 ramp_step: int = 5):
        self.gw = gateway
        self.start = max(1, int(start_per_model))
        self.max_per_model = max(self.start, int(max_per_model))
        self.global_max = max(2, int(global_max))
        self.ramp_step = max(1, int(ramp_step))
        self.target = {"A": self.start, "B": self.start}
        self.inflight = {"A": 0, "B": 0}
        self.max_inflight = 0
        self.max_inflight_pool = {"A": 0, "B": 0}
        self.queued_high_water = 0
        self.ramp_blocked = False
        self._cv = threading.Condition()
        self._stop = False

    # ---- internals -----------------------------------------------------
    def _pick(self, q) -> dict | None:
        for pool in ("A", "B"):
            if q[pool] and self.inflight[pool] < self.target[pool]:
                task = q[pool].popleft()
                self.inflight[pool] += 1
                total = self.inflight["A"] + self.inflight["B"]
                self.max_inflight = max(self.max_inflight, total)
                self.max_inflight_pool[pool] = max(self.max_inflight_pool[pool],
                                                   self.inflight[pool])
                return task
        return None

    def _maybe_ramp(self, q) -> None:
        if self.ramp_blocked:
            return
        if not any(q.values()):
            return
        for pool in ("A", "B"):
            if self.inflight[pool] >= self.target[pool] and q[pool]:
                self.target[pool] = min(self.target[pool] + self.ramp_step,
                                        self.max_per_model)

    def _call(self, task: dict, live: bool, stub: bool) -> dict:
        pool = task.get("pool", "A")
        model = self.gw.model_a if pool == "A" else self.gw.model_b
        t0 = time.time()
        if stub or not live:
            rec = self.gw.stub(model, task.get("prompt", ""),
                               reason="live_disabled" if not live else "load_test_stub")
        else:
            rec = self.gw.complete(model, task.get("prompt", ""),
                                   system=task.get("system", ""),
                                   seed=int(task.get("seed", 0)),
                                   json_mode=bool(task.get("json_mode", False)),
                                   num_predict=task.get("num_predict"))
        rec.update({"task_id": task.get("id"), "idx": int(task.get("idx", 0)),
                    "pool": pool, "model": model,
                    "worker_id": task.get("worker_id"),
                    "elapsed_s": round(time.time() - t0, 3)})
        return rec

    # ---- public --------------------------------------------------------
    def run(self, tasks: list[dict], live: bool = True,
            stub_from: int | None = None) -> dict:
        """Run every task. `stub_from` switches to labelled stubs past an index."""
        q = {"A": deque(), "B": deque()}
        for i, t in enumerate(tasks):
            t.setdefault("idx", i)
            q.setdefault(t.get("pool", "A"), deque()).append(t)
        results: list[dict] = []
        self._stop = False
        self.ramp_blocked = False
        self.queued_high_water = max(self.queued_high_water,
                                     len(q["A"]) + len(q["B"]))

        def worker() -> None:
            while True:
                with self._cv:
                    while not self._stop:
                        task = self._pick(q)
                        if task is not None:
                            break
                        self._cv.wait(0.25)
                    else:
                        return
                    self._maybe_ramp(q)
                stub = stub_from is not None and int(task["idx"]) >= stub_from
                rec = self._call(task, live, stub)
                with self._cv:
                    results.append(rec)
                    pool = task.get("pool", "A")
                    self.inflight[pool] -= 1
                    if not rec.get("ok"):
                        self.ramp_blocked = True
                    pending = (len(q["A"]) + len(q["B"])
                               + self.inflight["A"] + self.inflight["B"])
                    if pending == 0:
                        self._stop = True
                    self._cv.notify_all()

        n_threads = max(1, min(self.global_max, max(1, len(tasks))))
        threads = [threading.Thread(target=worker, daemon=True)
                   for _ in range(n_threads)]
        t0 = time.time()
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=3600)
        wall = round(time.time() - t0, 2)

        results.sort(key=lambda r: r.get("idx", 0))
        ok = sum(1 for r in results if r.get("ok"))
        stubs = sum(1 for r in results if r.get("stub"))
        live_ok = sum(1 for r in results if r.get("ok") and not r.get("stub"))
        by_pool: dict[str, dict] = {}
        for r in results:
            p = r.get("pool", "A")
            rec = by_pool.setdefault(p, {"n": 0, "ok": 0, "model": r.get("model")})
            rec["n"] += 1
            rec["ok"] += 1 if r.get("ok") else 0
        return {
            "n_tasks": len(results), "ok": ok, "failed": len(results) - ok,
            "live_ok": live_ok, "stubbed": stubs, "wall_s": wall,
            "start_per_model": self.start,
            "max_per_model": self.max_per_model,
            "global_max": self.global_max,
            "max_concurrency_achieved": self.max_inflight,
            "max_concurrency_per_pool": dict(self.max_inflight_pool),
            "final_targets": dict(self.target),
            "queue_high_water": self.queued_high_water,
            "by_pool": by_pool, "results": results,
        }
