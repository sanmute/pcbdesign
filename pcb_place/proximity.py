"""Keep chosen parts close to each other, e.g. a decoupling capacitor next to its chip.

penalty = w_proximity * sum over pairs of max(0, d - max_mm)

d is the shortest pad-centre distance between the two parts on a net they share,
ground nets excluded. Pairs come from config["proximity"].

Check a board file: python3 -m pcb_place.proximity board.kicad_pcb config.json
"""
from __future__ import annotations

import json
import math
import re
import sys

import numpy as np

from .sexpr import fnum, parse

_GROUND = re.compile(r"GND|VSS", re.IGNORECASE)


def _closest(a: np.ndarray, b: np.ndarray) -> float:
    d = a[:, None, :] - b[None, :, :]
    return float(np.sqrt((d * d).sum(axis=2)).min())


class Proximity:
    def __init__(self, board, config: dict, slices: list[slice]):
        self.weight = float(config.get("weights", {}).get("proximity", 20.0))
        index = {p.ref: i for i, p in enumerate(board.parts)}
        self.pairs = []
        for item in config.get("proximity", []):
            missing = [r for r in (item["part"], item["to"]) if r not in index]
            if missing:
                raise ValueError(f"proximity: no such part on the board: {missing}")
            a, b = index[item["part"]], index[item["to"]]
            pa, pb = board.parts[a], board.parts[b]
            shared = [n for n in set(pa.pad_net) & set(pb.pad_net)
                      if board.nets[n] and not _GROUND.search(board.nets[n])]
            if not shared:
                raise ValueError(f"proximity: {item['part']} and {item['to']} share no non-ground net")
            rows = [(np.array([slices[a].start + k for k, n in enumerate(pa.pad_net) if n == net]),
                     np.array([slices[b].start + k for k, n in enumerate(pb.pad_net) if n == net]))
                    for net in shared]
            self.pairs.append((a, b, rows, float(item.get("max_mm", 5.0))))
        self.excess = np.zeros(len(self.pairs))

    def _pair(self, P: np.ndarray, k: int) -> float:
        _, _, rows, limit = self.pairs[k]
        return max(0.0, min(_closest(P[ra], P[rb]) for ra, rb in rows) - limit)

    def full(self, P: np.ndarray) -> None:
        for k in range(len(self.pairs)):
            self.excess[k] = self._pair(P, k)

    def update(self, P: np.ndarray, changed: list[int]):
        saved = self.excess.copy()
        for k, (a, b, _, _) in enumerate(self.pairs):
            if a in changed or b in changed:
                self.excess[k] = self._pair(P, k)

        def undo():
            self.excess[:] = saved

        return undo

    def total_excess(self) -> float:
        return float(self.excess.sum())


def _pads_by_ref(path: str) -> dict:
    root = parse(open(path, encoding="utf-8").read())
    out = {}
    for fp in [*root.children("footprint"), *root.children("module")]:
        ref = None
        for p in fp.children("property"):
            if str(p.atoms()[0]) == "Reference":
                ref = str(p.atoms()[1])
        for t in fp.children("fp_text"):
            if str(t.atoms()[0]) == "reference":
                ref = str(t.atoms()[1])
        at = fp.child("at").atoms()
        x, y = fnum(at[0]), fnum(at[1])
        rot = math.radians(fnum(at[2]) if len(at) > 2 and at[2] not in ("locked", "unlocked") else 0.0)
        pads = []
        for pad in fp.children("pad"):
            pa, net = pad.child("at").atoms(), pad.child("net")
            px, py = fnum(pa[0]), fnum(pa[1])
            if net is not None and net.atoms():
                pads.append((str(net.atoms()[-1]), x + px * math.cos(rot) + py * math.sin(rot),
                             y - px * math.sin(rot) + py * math.cos(rot)))
        out[ref] = pads
    return out


def main(board_path: str, config_path: str) -> None:
    parts = _pads_by_ref(board_path)
    config = json.loads(open(config_path, encoding="utf-8").read())
    for item in config.get("proximity", []):
        a, b, limit = item["part"], item["to"], float(item.get("max_mm", 5.0))
        d = min((math.hypot(x - x2, y - y2) for n, x, y in parts[a] for n2, x2, y2 in parts[b]
                 if n == n2 and not _GROUND.search(n)), default=float("nan"))
        print(f"{a:5} -> {b:4} {d:7.1f} mm  (limit {limit:.1f})  {'ok' if d <= limit else 'TOO FAR'}")


if __name__ == "__main__":
    main(*sys.argv[1:])
