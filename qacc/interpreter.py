"""Shared typed interpreter for agent state and rule edits.

Agent state is a record of typed fields; a rule is a *program* over those
fields. Instructions are validated, versioned, and applied only at a
deterministic step boundary, so a run can be replayed from the recorded
instruction log without calling any model again.
"""
from __future__ import annotations

import hashlib
import json

# field -> (type, min, max)
SCHEMA = {
    "gamma":       ("float", 0.0, 8.0),
    "quorum":      ("float", 0.1, 1.0),
    "support_tol": ("float", 0.0, 1.0),
    "top_k":       ("int", 1, 50),
    "seed_n":      ("int", 1, 12),
    "step_n":      ("int", 1, 12),
    "max_rounds":  ("int", 1, 24),
}
ALLOWED_OPS = ("SET", "NUDGE", "FUSE", "REVERT", "SELF_PATCH")

DEFAULT_PROGRAM = {"gamma": 2.0, "quorum": 0.75, "support_tol": 0.6,
                   "top_k": 4, "seed_n": 2, "step_n": 2, "max_rounds": 8}


class InvalidInstruction(ValueError):
    pass


def coerce(field: str, raw):
    kind, lo, hi = SCHEMA[field]
    val = int(round(float(raw))) if kind == "int" else float(raw)
    if not (lo <= val <= hi):
        raise InvalidInstruction("%s=%r outside [%s,%s]" % (field, raw, lo, hi))
    return val


def parse_patch(text: str) -> list[tuple]:
    """Parse a constrained self-coding patch, e.g. 'SET gamma 3.0; NUDGE top_k 2'.

    Anything outside the grammar or the schema is rejected -- a worker cannot
    smuggle arbitrary code into the interpreter.
    """
    ops = []
    for chunk in [c.strip() for c in str(text).replace("\n", ";").split(";")]:
        if not chunk:
            continue
        parts = chunk.split()
        op = parts[0].upper()
        if op not in ("SET", "NUDGE"):
            raise InvalidInstruction("op %r not allowed in a patch" % op)
        if len(parts) != 3:
            raise InvalidInstruction("expected '%s <field> <value>', got %r"
                                      % (op, chunk))
        field = parts[1]
        if field not in SCHEMA:
            raise InvalidInstruction("unknown field %r (allowed: %s)"
                                      % (field, sorted(SCHEMA)))
        ops.append((op, field, parts[2]))
    if not ops:
        raise InvalidInstruction("empty patch")
    return ops


def program_digest(prog: dict) -> str:
    return hashlib.sha256(json.dumps(prog, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


class Interpreter:
    """Deterministic, versioned interpreter over rule programs."""

    def __init__(self, program: dict | None = None, boundary: int = 1):
        self.prog = dict(program or DEFAULT_PROGRAM)
        for k, v in list(self.prog.items()):
            if k in SCHEMA:
                self.prog[k] = coerce(k, v)
        self.boundary = max(1, int(boundary))
        self.history: list[dict] = []
        self.version = 0
        self.rejected: list[dict] = []
        self.digests = [program_digest(self.prog)]

    def apply(self, step: int, op: str, author: str = "system",
              field: str | None = None, value=None, patch: str | None = None,
              other: dict | None = None) -> dict:
        rec = {"step": int(step), "op": op, "author": author, "field": field,
               "value": value, "patch": patch,
               "version_before": self.version}
        try:
            if step % self.boundary != 0:
                raise InvalidInstruction(
                    "instruction at step %d is not on a boundary of %d"
                    % (step, self.boundary))
            if op == "SET":
                self.prog[field] = coerce(field, value)
            elif op == "NUDGE":
                self.prog[field] = coerce(field, self.prog[field] + float(value))
            elif op == "FUSE":
                if not other:
                    raise InvalidInstruction("FUSE needs another program")
                for k in list(self.prog):
                    if k in SCHEMA and k in other:
                        self.prog[k] = coerce(k, (self.prog[k] + other[k]) / 2.0)
            elif op == "REVERT":
                for _ in range(int(value or 1)):
                    if not self.history:
                        raise InvalidInstruction("nothing to revert")
                    self.history.pop()
                self.rebuild()
            elif op == "SELF_PATCH":
                ops = parse_patch(patch or "")      # validate everything first
                staged = dict(self.prog)
                for pop, pfield, pval in ops:
                    if pop == "SET":
                        staged[pfield] = coerce(pfield, pval)
                    else:
                        staged[pfield] = coerce(pfield, staged[pfield] + float(pval))
                self.prog = staged                    # commit atomically
                rec["patch_ops"] = len(ops)
            else:
                raise InvalidInstruction("unknown op %r" % op)
            self.version += 1
            rec.update(ok=True, version_after=self.version,
                       program=dict(self.prog))
            if op != "REVERT":
                self.history.append({"step": step, "op": op, "author": author,
                                     "field": field, "value": value,
                                     "patch": patch, "other": other})
            self.digests.append(program_digest(self.prog))
        except (InvalidInstruction, KeyError, TypeError, ValueError) as e:
            rec.update(ok=False, error="%s: %s" % (type(e).__name__, e),
                       version_after=self.version)
            self.rejected.append(rec)
        return rec

    def rebuild(self) -> None:
        """Recompute the program from scratch after a REVERT."""
        self.prog = dict(DEFAULT_PROGRAM)
        for k, v in list(self.prog.items()):
            self.prog[k] = coerce(k, v)
        self.digests = [program_digest(self.prog)]
        for h in self.history:
            op = h["op"]
            if op == "SET":
                self.prog[h["field"]] = coerce(h["field"], h["value"])
            elif op == "NUDGE":
                self.prog[h["field"]] = coerce(
                    h["field"], self.prog[h["field"]] + float(h["value"]))
            elif op == "FUSE" and h.get("other"):
                for k in list(self.prog):
                    if k in SCHEMA and k in h["other"]:
                        self.prog[k] = coerce(k, (self.prog[k] + h["other"][k]) / 2.0)
            elif op == "SELF_PATCH" and h.get("patch"):
                for pop, pfield, pval in parse_patch(h["patch"]):
                    self.prog[pfield] = coerce(
                        pfield, float(pval) if pop == "SET"
                        else self.prog[pfield] + float(pval))
            self.digests.append(program_digest(self.prog))

    # ---- replay --------------------------------------------------------
    def replay(self, log: list[dict]) -> dict:
        """Rebuild a program from a recorded instruction log."""
        fresh = Interpreter(DEFAULT_PROGRAM, self.boundary)
        for e in log:
            fresh.apply(e["step"], e["op"], e.get("author", "system"),
                        e.get("field"), e.get("value"), e.get("patch"),
                        e.get("other"))
        return {"program": fresh.prog, "digest": program_digest(fresh.prog),
                "rejected": len(fresh.rejected)}

    def forward_inverse_check(self, log: list[dict]) -> dict:
        """Round 10: forward then REVERT must return the exact prior program."""
        start = dict(DEFAULT_PROGRAM)
        for k, v in list(start.items()):
            start[k] = coerce(k, v)
        fwd = Interpreter(start, self.boundary)
        for e in log:
            fwd.apply(e["step"], e["op"], e.get("author", "system"),
                      e.get("field"), e.get("value"), e.get("patch"),
                      e.get("other"))
        forward = dict(fwd.prog)
        n_ops = len(fwd.history)
        # Rebuild the identical forward state (and its history) from the log,
        # then unwind it one REVERT at a time.
        back = Interpreter(start, self.boundary)
        for e in log:
            back.apply(e["step"], e["op"], e.get("author", "system"),
                       e.get("field"), e.get("value"), e.get("patch"),
                       e.get("other"))
        for _ in range(n_ops):
            back.apply(1, "REVERT", "verifier", value=1)
        return {"forward": forward, "roundtrip": dict(back.prog),
                "identical": back.prog == start, "inverse_ops": n_ops,
                "start": start}
