"""Placement objective with incremental updates.

total = w_hpwl * HPWL
      + w_overlap * (sum of pairwise courtyard overlap areas, mm^2)
      + w_outside * (courtyard area outside the placement area, plus
        courtyard area inside footprint keepouts, mm^2)
      + w_thermal * sum over hot pairs of max(0, d_min - gap)^2

Courtyards are approximated by their axis-aligned bounding box in board
orientation (exact for rectangular courtyards at multiples of 90 degrees).
The thermal gap is the edge-to-edge distance between two hot parts'
courtyard boxes. The placement area is the Edge.Cuts bounding box shrunk by
edge_margin_mm.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .board import Board, rotate, rotated_bbox
from .proximity import Proximity


@dataclass
class State:
    x: np.ndarray
    y: np.ndarray
    rot: np.ndarray

    @classmethod
    def from_board(cls, board: Board) -> "State":
        return cls(
            x=np.array([p.x for p in board.parts], dtype=float),
            y=np.array([p.y for p in board.parts], dtype=float),
            rot=np.array([p.rot for p in board.parts], dtype=float),
        )

    def copy(self) -> "State":
        return State(self.x.copy(), self.y.copy(), self.rot.copy())


@dataclass
class Terms:
    hpwl: float
    overlap: float
    outside: float
    thermal: float
    total: float
    proximity: float = 0.0

    def to_dict(self) -> dict:
        return {k: round(float(v), 6) for k, v in self.__dict__.items()}


def hpwl_of(board: Board, state: State) -> float:
    """Plain, non-incremental HPWL (reference implementation)."""
    pts: dict[int, list] = {}
    for i, p in enumerate(board.parts):
        if len(p.pad_local) == 0:
            continue
        absl = rotate(p.pad_local, state.rot[i]) + [state.x[i], state.y[i]]
        for n, xy in zip(p.pad_net, absl):
            pts.setdefault(n, []).append(xy)
    total = 0.0
    for xs in pts.values():
        if len(xs) > 1:
            a = np.array(xs)
            total += np.ptp(a[:, 0]) + np.ptp(a[:, 1])
    return float(total)


class Objective:
    def __init__(self, board: Board, config: dict):
        w = config.get("weights", {})
        for key in ("hpwl", "overlap", "outside", "thermal"):
            if key not in w:
                raise ValueError(f"config.json: weights.{key} is missing")
        self.w_hpwl = float(w["hpwl"])
        self.w_overlap = float(w["overlap"])
        self.w_outside = float(w["outside"])
        self.w_thermal = float(w["thermal"])
        self.hot_min = float(config.get("hot_min_distance_mm", 5.0))
        margin = float(config.get("edge_margin_mm", 0.0))
        half_space = float(config.get("courtyard_spacing_mm", 0.0)) / 2.0
        x0, y0, x1, y1 = board.outline
        self.area = (x0 + margin, y0 + margin, x1 - margin, y1 - margin)

        self.board = board
        self.keepouts = list(board.keepouts)
        # Pads, not bodies, must stay off copper text; the margin covers pad radius plus clearance.
        m = float(config.get("pad_keepout_margin_mm", 1.1))
        self.pad_keepouts = [(a - m, b - m, c + m, d + m) for a, b, c, d in board.pad_keepouts]
        n = len(board.parts)
        self.n = n
        self.court = [
            (c[0] - half_space, c[1] - half_space, c[2] + half_space, c[3] + half_space)
            for c in (p.court_local for p in board.parts)
        ]
        side = np.array([p.side == "top" for p in board.parts])
        collide = side[:, None] == side[None, :]
        if config.get("through_hole_blocks_both_sides", False):
            through = np.array([p.through_hole for p in board.parts])
            collide = collide | through[:, None] | through[None, :]
        self.same_side = collide & ~np.eye(n, dtype=bool)

        # Global pad array: part i owns rows slices[i].
        self.slices = []
        start = 0
        for p in board.parts:
            self.slices.append(slice(start, start + len(p.pad_local)))
            start += len(p.pad_local)
        self.P = np.zeros((start, 2))
        net_rows: dict[int, list[int]] = {}
        for i, p in enumerate(board.parts):
            for k, net in enumerate(p.pad_net):
                net_rows.setdefault(net, []).append(self.slices[i].start + k)
        self.net_ids = sorted(n_ for n_, rows in net_rows.items() if len(rows) > 1)
        self.net_rows = [np.array(net_rows[n_]) for n_ in self.net_ids]
        pos_of = {n_: k for k, n_ in enumerate(self.net_ids)}
        self.part_nets = [sorted({pos_of[nn] for nn in p.pad_net if nn in pos_of}) for p in board.parts]

        hot = set(config.get("hot_parts", []))
        hot_idx = [i for i, p in enumerate(board.parts) if p.ref in hot]
        self.hot_pairs = [(a, b) for k, a in enumerate(hot_idx) for b in hot_idx[k + 1:]]

        self.bbox = np.zeros((n, 4))
        self.ov = np.zeros((n, n))
        self.outside = np.zeros(n)
        self.on_text = np.zeros(n)
        self.net_hpwl = np.zeros(len(self.net_ids))
        self.thermal = 0.0
        self.proximity = Proximity(board, config, self.slices)

    # ------------------------------------------------------------ evaluation

    def _place_part(self, state: State, i: int) -> None:
        p = self.board.parts[i]
        cx, cy, r = state.x[i], state.y[i], state.rot[i]
        if len(p.pad_local):
            self.P[self.slices[i]] = rotate(p.pad_local, r) + (cx, cy)
        b = rotated_bbox(self.court[i], r)
        self.bbox[i] = (cx + b[0], cy + b[1], cx + b[2], cy + b[3])
        self.on_text[i] = self._pads_on_text(p, cx, cy, r)
        self.outside[i] = self._outside_area(self.bbox[i]) + self._keepout_area(self.bbox[i]) + self.on_text[i]

    def _pads_on_text(self, part, cx, cy, rot) -> int:
        if not self.pad_keepouts or part.all_pads is None or not len(part.all_pads):
            return 0
        pts = rotate(part.all_pads, rot) + (cx, cy)
        hit = np.zeros(len(pts), dtype=bool)
        for x0, y0, x1, y1 in self.pad_keepouts:
            hit |= (pts[:, 0] > x0) & (pts[:, 0] < x1) & (pts[:, 1] > y0) & (pts[:, 1] < y1)
        return int(hit.sum())

    def _outside_area(self, b) -> float:
        a = self.area
        total = (b[2] - b[0]) * (b[3] - b[1])
        ix = max(0.0, min(b[2], a[2]) - max(b[0], a[0]))
        iy = max(0.0, min(b[3], a[3]) - max(b[1], a[1]))
        return total - ix * iy

    def _keepout_area(self, b) -> float:
        total = 0.0
        for k in self.keepouts:
            ix = max(0.0, min(b[2], k[2]) - max(b[0], k[0]))
            iy = max(0.0, min(b[3], k[3]) - max(b[1], k[1]))
            total += ix * iy
        return total

    def _overlap_row(self, i: int) -> np.ndarray:
        b, B = self.bbox[i], self.bbox
        ix = np.clip(np.minimum(b[2], B[:, 2]) - np.maximum(b[0], B[:, 0]), 0, None)
        iy = np.clip(np.minimum(b[3], B[:, 3]) - np.maximum(b[1], B[:, 1]), 0, None)
        return np.where(self.same_side[i], ix * iy, 0.0)

    def _net(self, k: int) -> float:
        pts = self.P[self.net_rows[k]]
        return float(np.ptp(pts[:, 0]) + np.ptp(pts[:, 1]))

    def _thermal(self) -> float:
        total = 0.0
        for a, b in self.hot_pairs:
            A, B = self.bbox[a], self.bbox[b]
            dx = max(0.0, max(A[0], B[0]) - min(A[2], B[2]))
            dy = max(0.0, max(A[1], B[1]) - min(A[3], B[3]))
            short = self.hot_min - float(np.hypot(dx, dy))
            if short > 0:
                total += short * short
        return total

    def full(self, state: State) -> Terms:
        for i in range(self.n):
            self._place_part(state, i)
        for i in range(self.n):
            self.ov[i] = self._overlap_row(i)
        for k in range(len(self.net_ids)):
            self.net_hpwl[k] = self._net(k)
        self.thermal = self._thermal()
        self.proximity.full(self.P)
        return self.terms()

    def terms(self) -> Terms:
        hpwl = float(self.net_hpwl.sum())
        overlap = float(self.ov.sum() / 2.0)
        outside = float(self.outside.sum())
        thermal = self.thermal
        total = (self.w_hpwl * hpwl + self.w_overlap * overlap
                 + self.w_outside * outside + self.w_thermal * thermal)
        excess = self.proximity.total_excess()
        total += self.proximity.weight * excess
        return Terms(hpwl, overlap, outside, thermal, total, excess)

    def update(self, state: State, changed: list[int]):
        """Recompute everything that depends on the changed parts.

        Returns (total, undo). Call undo() to restore the caches if the move
        is rejected (the caller restores the state arrays).
        """
        nets = sorted({k for i in changed for k in self.part_nets[i]})
        saved = (
            [self.P[self.slices[i]].copy() for i in changed],
            self.bbox[changed].copy(),
            self.ov[changed].copy(),
            self.outside[changed].copy(),
            self.on_text[changed].copy(),
            self.net_hpwl[nets].copy(),
            self.thermal,
        )
        for i in changed:
            self._place_part(state, i)
        for i in changed:
            row = self._overlap_row(i)
            self.ov[i] = row
            self.ov[:, i] = row
        for k in nets:
            self.net_hpwl[k] = self._net(k)
        if self.hot_pairs:
            self.thermal = self._thermal()
        undo_proximity = self.proximity.update(self.P, changed)

        def undo():
            pads, bbox, ov_rows, outside, on_text, net_h, thermal = saved
            for i, v in zip(changed, pads):
                self.P[self.slices[i]] = v
            self.bbox[changed] = bbox
            for i, row in zip(changed, ov_rows):
                self.ov[i] = row
                self.ov[:, i] = row
            self.outside[changed] = outside
            self.on_text[changed] = on_text
            self.net_hpwl[nets] = net_h
            self.thermal = thermal
            undo_proximity()

        return self.terms().total, undo


def evaluate(board: Board, config: dict, state: State) -> Terms:
    return Objective(board, config).full(state)
