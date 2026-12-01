"""Ideal statevector simulations for the quantum rounds (16, 17).

These are simulations of *known* physics with matched classical controls. They
are included as apparatus checks, not as claims of new physics: a simulated CHSH
violation is a property of the simulator's algebra, and simulated teleportation
fidelity of 1.0 is textbook. Reporting is explicit about that.
"""
from __future__ import annotations

import math

import numpy as np


def kron(*states: np.ndarray) -> np.ndarray:
    out = np.array([1.0 + 0j])
    for s in states:
        out = np.kron(out, np.asarray(s, dtype=complex))
    return out


def h_gate(psi: np.ndarray, n: int, q: int) -> np.ndarray:
    psi = psi.reshape((2 ** q, 2, 2 ** (n - q - 1)))
    h = np.array([[1, 1], [1, -1]]) / math.sqrt(2)
    return np.einsum("ij,ajb->aib", h, psi).reshape(-1)


def cnot(psi: np.ndarray, n: int, ctrl: int, tgt: int) -> np.ndarray:
    idx = np.arange(2 ** n)
    ctrl_bit = (idx >> (n - 1 - ctrl)) & 1
    new_idx = idx ^ ((ctrl_bit) << (n - 1 - tgt))
    out = np.zeros_like(psi)
    out[new_idx] = psi[idx]
    return out


def z_gate(psi: np.ndarray, n: int, q: int) -> np.ndarray:
    out = psi.copy()
    for i in range(2 ** n):
        if (i >> (n - 1 - q)) & 1:
            out[i] = -out[i]
    return out


def x_gate(psi: np.ndarray, n: int, q: int) -> np.ndarray:
    idx = np.arange(2 ** n)
    new_idx = idx ^ (1 << (n - 1 - q))
    out = np.zeros_like(psi)
    out[new_idx] = psi[idx]
    return out


def _expect(psi: np.ndarray, op: np.ndarray) -> float:
    return float(np.real(np.vdot(psi, op @ psi)))


def _pauli_axis(theta: float) -> np.ndarray:
    return np.array([[math.cos(theta), math.sin(theta)],
                     [math.sin(theta), -math.cos(theta)]], dtype=complex)


def chsh(seed: int = 7, lhv_samples: int = 20000) -> dict:
    """Exact quantum CHSH value on |Phi+>, plus a sampled local-hidden-variable
    control with the same measurement angles."""
    phi_plus = kron([1, 0], [1, 0]) + kron([0, 1], [0, 1])
    phi_plus = phi_plus / np.linalg.norm(phi_plus)
    angles = {"a0": 0.0, "a1": math.pi / 2, "b0": math.pi / 4, "b1": 3 * math.pi / 4}

    def e_qm(a: float, b: float) -> float:
        return _expect(phi_plus, np.kron(_pauli_axis(a), _pauli_axis(b)))

    qm = {"a0b0": e_qm(angles["a0"], angles["b0"]),
          "a0b1": e_qm(angles["a0"], angles["b1"]),
          "a1b0": e_qm(angles["a1"], angles["b0"]),
          "a1b1": e_qm(angles["a1"], angles["b1"])}
    s_qm = qm["a0b0"] - qm["a0b1"] + qm["a1b0"] + qm["a1b1"]

    rng = np.random.default_rng(seed)
    lam = rng.uniform(0, 2 * math.pi, lhv_samples)
    sign = lambda x: np.where(np.cos(x) >= 0, 1.0, -1.0)  # noqa: E731
    lhv = {}
    for ka, a in (("a0", angles["a0"]), ("a1", angles["a1"])):
        for kb, b in (("b0", angles["b0"]), ("b1", angles["b1"])):
            lhv[ka + kb] = float(np.mean(sign(a - lam) * sign(b - lam)))
    s_lhv = lhv["a0b0"] - lhv["a0b1"] + lhv["a1b0"] + lhv["a1b1"]
    return {"quantum": {k: round(v, 6) for k, v in qm.items()},
            "quantum_S": round(s_qm, 6),
            "classical": {k: round(v, 6) for k, v in lhv.items()},
            "classical_S": round(s_lhv, 6),
            "classical_bound": 2.0,
            "quantum_bound": round(2 * math.sqrt(2), 6),
            "lhv_samples": lhv_samples,
            "note": "ideal simulation of known physics, not a discovery"}


def teleport(theta: float = 1.1, phi: float = 0.4) -> dict:
    """Ideal teleportation of cos(t/2)|0> + e^{i p} sin(t/2)|1>."""
    state = np.array([math.cos(theta / 2),
                      complex(math.cos(phi), math.sin(phi)) * math.sin(theta / 2)])
    bell = (kron([1, 0], [1, 0]) + kron([0, 1], [0, 1])) / math.sqrt(2)
    psi = kron(state, bell)
    psi = cnot(psi, 3, 0, 1)
    psi = h_gate(psi, 3, 0)
    blocks = psi.reshape(2, 2, 2)
    fidelities = {}
    for m0 in (0, 1):
        for m1 in (0, 1):
            vec = blocks[m0, m1, :]
            norm = float(np.linalg.norm(vec)) or 1.0
            corrected = vec
            if m0:
                corrected = z_gate(corrected, 1, 0)
            if m1:
                corrected = x_gate(corrected, 1, 0)
            fidelities["m%d%d" % (m0, m1)] = round(
                float(abs(np.vdot(state, corrected / norm)) ** 2), 6)
    no_correction = {}
    for m0 in (0, 1):
        for m1 in (0, 1):
            vec = blocks[m0, m1, :]
            norm = float(np.linalg.norm(vec)) or 1.0
            no_correction["m%d%d" % (m0, m1)] = round(
                float(abs(np.vdot(state, vec / norm)) ** 2), 6)
    return {"theta": theta, "phi": round(phi, 6),
            "fidelity_with_correction": round(min(fidelities.values()), 6),
            "fidelity_no_correction": round(float(np.mean(list(no_correction.values()))), 6),
            "classical_limit_fidelity": round(2 / 3, 6),
            "outcomes": 4,
            "note": "ideal simulation; 1.0 fidelity is the textbook result"}
