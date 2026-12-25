"""Simulated annealing over translate / rotate-90 / same-footprint swap moves."""
from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from .board import Board
from .objective import Objective, State, Terms


@dataclass
class AnnealResult:
    best: State
    best_terms: Terms
    initial_terms: Terms
    iterations: int
    accepted: int
    accepted_by_move: dict[str, int]
    stop_reason: str
    t_start: float
    t_end: float
    history: list[dict] = field(default_factory=list)


def _snap(v: float, grid: float) -> float:
    return round(v / grid) * grid if grid > 0 else v


def anneal(board: Board, config: dict, state: State | None = None,
           log: Callable[[str], None] = print) -> AnnealResult:
    cfg = config.get("anneal", {})
    seed = config.get("seed")
    if seed is None:
        raise ValueError("config.json: seed is missing")
    rng = np.random.default_rng(int(seed))
    max_iter = int(cfg.get("max_iterations", 20000))
    stall = int(cfg.get("stall_iterations", 5000))
    log_every = int(cfg.get("log_every", 500))
    grid = float(cfg.get("grid_mm", 0.0))
    step_max = float(cfg.get("max_translate_mm", 10.0))
    step_min = float(cfg.get("min_translate_mm", 0.25))
    probs = cfg.get("move_probabilities", {"translate": 0.7, "rotate": 0.2, "swap": 0.1})

    state = (state or State.from_board(board)).copy()
    obj = Objective(board, config)
    initial = obj.full(state)
    current = initial.total

    movable = [i for i, p in enumerate(board.parts) if not p.fixed]
    groups: dict[str, list[int]] = {}
    for i in movable:
        groups.setdefault(board.parts[i].footprint, []).append(i)
    swap_groups = [g for g in groups.values() if len(g) > 1]

    kinds = ["translate", "rotate", "swap"]
    weights = np.array([float(probs.get(k, 0.0)) for k in kinds])
    if not swap_groups:
        weights[2] = 0.0
    if not movable or weights.sum() <= 0:
        return AnnealResult(state, initial, initial, 0, 0, {k: 0 for k in kinds},
                            "nothing to move", 0.0, 0.0)
    weights = weights / weights.sum()

    ax0, ay0, ax1, ay1 = obj.area

    def propose(step: float) -> tuple[str, list[int], list[tuple]]:
        kind = kinds[int(rng.choice(3, p=weights))]
        if kind == "translate":
            i = movable[int(rng.integers(len(movable)))]
            dx, dy = rng.uniform(-step, step, size=2)
            nx = _snap(min(max(state.x[i] + dx, ax0), ax1), grid)
            ny = _snap(min(max(state.y[i] + dy, ay0), ay1), grid)
            return kind, [i], [(nx, ny, state.rot[i])]
        if kind == "rotate":
            i = movable[int(rng.integers(len(movable)))]
            d = 90.0 if rng.random() < 0.5 else -90.0
            return kind, [i], [(state.x[i], state.y[i], (state.rot[i] + d) % 360.0)]
        g = swap_groups[int(rng.integers(len(swap_groups)))]
        a, b = (int(v) for v in rng.choice(g, size=2, replace=False))
        return kind, [a, b], [(state.x[b], state.y[b], state.rot[b]),
                              (state.x[a], state.y[a], state.rot[a])]

    def apply(idx, poses):
        old = [(state.x[i], state.y[i], state.rot[i]) for i in idx]
        for i, (x, y, r) in zip(idx, poses):
            state.x[i], state.y[i], state.rot[i] = x, y, r
        return old

    # Starting temperature: accept ~80% of uphill moves at the start.
    t_cfg = cfg.get("t_start", "auto")
    if t_cfg == "auto":
        ups = []
        for _ in range(200):
            _, idx, poses = propose(step_max)
            old = apply(idx, poses)
            total, undo = obj.update(state, idx)
            if total > current:
                ups.append(total - current)
            undo()
            apply(idx, old)
        # "median" ignores the few moves that hit a large overlap or outline penalty.
        average = np.median if cfg.get("t_start_statistic") == "median" else np.mean
        t0 = (float(average(ups)) / -math.log(0.8)) if ups else 1.0
    else:
        t0 = float(t_cfg)
    t_end = t0 * float(cfg.get("t_end_fraction", 1e-3))
    if "t_end" in cfg:  # absolute cap, so a large T0 cannot leave the run hot to the end
        t_end = min(t_end, float(cfg["t_end"]))
    ratio = t_end / t0

    # Hard limit: no pair may overlap more, and no part may stick out further, than in the input.
    strict = bool(config.get("no_new_overlap", False))
    obj.full(state)
    ov0, outside0, text0 = obj.ov.copy(), obj.outside.copy(), obj.on_text.copy()

    best_state, best_total, last_improve = state.copy(), current, 0
    accepted = 0
    accepted_by = {k: 0 for k in kinds}
    history: list[dict] = []
    stop = "iteration budget"
    log(f"anneal: seed={seed} parts={len(board.parts)} movable={len(movable)} "
        f"swap_groups={len(swap_groups)} T0={t0:.4g} T_end={t_end:.4g} start={current:.4f}")

    it = 0
    for it in range(1, max_iter + 1):
        frac = it / max_iter
        T = t0 * ratio ** frac
        heat = math.log(T / t_end) / math.log(t0 / t_end) if t0 > t_end else 0.0
        step = step_min + (step_max - step_min) * heat

        kind, idx, poses = propose(step)
        old = apply(idx, poses)
        total, undo = obj.update(state, idx)
        delta = total - current
        illegal = strict and bool(np.any(obj.ov[idx] > ov0[idx] + 1e-6)
                                  or np.any(obj.outside[idx] > outside0[idx] + 1e-6)
                                  or np.any(obj.on_text[idx] > text0[idx]))
        if not illegal and (delta <= 0 or rng.random() < math.exp(-delta / T)):
            current = total
            accepted += 1
            accepted_by[kind] += 1
            if current < best_total - 1e-9:
                best_total, best_state, last_improve = current, state.copy(), it
        else:
            undo()
            apply(idx, old)

        if it % log_every == 0:
            t = obj.terms()
            history.append({"iteration": it, "temperature": T, "current": current,
                            "best": best_total, "hpwl": t.hpwl, "accepted": accepted})
            log(f"iter {it:6d}  T={T:9.4g}  current={current:10.4f}  best={best_total:10.4f}  "
                f"hpwl={t.hpwl:9.3f}  overlap={t.overlap:7.3f}  accepted={accepted}")
        if it - last_improve >= stall:
            stop = f"best objective unchanged for {stall} iterations"
            break

    best_terms = Objective(board, config).full(best_state)
    log(f"anneal: stopped after {it} iterations ({stop}); best={best_terms.total:.4f} "
        f"hpwl={best_terms.hpwl:.3f} accepted={accepted}")
    return AnnealResult(best_state, best_terms, initial, it, accepted, accepted_by, stop,
                        t0, t_end, history)
