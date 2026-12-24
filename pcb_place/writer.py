"""Write a candidate board by patching footprint positions in the original text.

Only these spans change:
- each moved footprint's own (at x y [angle]);
- when a footprint rotates, the angle of its pads, properties and texts, which
  KiCad stores as absolute orientation (their x/y are in the footprint frame
  and stay as they are);
- optionally, tracks and vias on nets that touch a moved footprint, because
  their copper no longer reaches the pads.
Everything else stays byte-for-byte identical. The source file is never written.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .board import Board, _footprint_ref
from .objective import State
from .sexpr import Node, QStr, fmt_num, fnum, parse

_ANGLED_CHILDREN = ("pad", "property", "fp_text")


@dataclass
class WriteInfo:
    path: Path
    moved: list[str]
    rotated: list[str]
    removed_items: int
    cleared_nets: list[str]


def _norm(a: float) -> float:
    a = round(a % 360.0, 6)
    return 0.0 if a in (0.0, 360.0) else a


def _at_text(at: Node, x: float, y: float, angle: float, always_angle: bool) -> str:
    extra = [str(a) for a in at.atoms()[3:]]
    parts = ["at", fmt_num(x), fmt_num(y)]
    if angle != 0.0 or always_angle:
        parts.append(fmt_num(angle))
    return "(" + " ".join(parts + extra) + ")"


def _line_span(text: str, start: int, end: int) -> tuple[int, int]:
    """Widen [start, end) to swallow the node's indentation and preceding newline."""
    s = start
    while s > 0 and text[s - 1] in " \t":
        s -= 1
    if s > 0 and text[s - 1] == "\n":
        s -= 1
    return s, end


def write_candidate(src: Path, dst: Path, board: Board, state: State, config: dict) -> WriteInfo:
    src, dst = Path(src), Path(dst)
    if dst.resolve() == src.resolve():
        raise ValueError(f"refusing to overwrite the original board {src}")
    text = src.read_text(encoding="utf-8")
    root = parse(text)
    index = {p.ref: i for i, p in enumerate(board.parts)}

    edits: list[tuple[int, int, str]] = []
    moved, rotated, touched_nets = [], [], set()
    for fp in [*root.children("footprint"), *root.children("module")]:
        ref = _footprint_ref(fp)
        if ref not in index:
            continue
        i = index[ref]
        at = fp.child("at")
        a = at.atoms()
        ox, oy = fnum(a[0]), fnum(a[1])
        orot = _norm(fnum(a[2]) if len(a) > 2 and a[2] not in ("locked", "unlocked") else 0.0)
        nx, ny, nrot = float(state.x[i]), float(state.y[i]), _norm(float(state.rot[i]))
        dx_moved = abs(nx - ox) > 1e-9 or abs(ny - oy) > 1e-9
        delta = _norm(nrot - orot)
        if not dx_moved and delta == 0.0:
            continue
        moved.append(ref)
        edits.append((at.start, at.end, _at_text(at, nx, ny, nrot, always_angle=False)))
        if delta != 0.0:
            rotated.append(ref)
            for child in fp.children():
                if child.name not in _ANGLED_CHILDREN:
                    continue
                cat = child.child("at")
                if cat is None:
                    continue
                ca = cat.atoms()
                cang = fnum(ca[2]) if len(ca) > 2 and ca[2] not in ("locked", "unlocked") else 0.0
                edits.append((cat.start, cat.end,
                              _at_text(cat, fnum(ca[0]), fnum(ca[1]), _norm(cang + delta),
                                       always_angle=child.name != "pad")))
        for pad in fp.children("pad"):
            net = pad.child("net")
            if net is not None and net.atoms():
                touched_nets.add(str(net.atoms()[-1]))

    removed = 0
    cleared: list[str] = []
    strip_all = bool(moved) and config.get("routing", {}).get("remove_all_tracks", False)
    if strip_all or (config.get("routing", {}).get("remove_tracks_on_moved_nets", True) and touched_nets):
        number_to_name = {str(n.atoms()[0]): str(n.atoms()[1])
                          for n in root.children("net") if len(n.atoms()) >= 2}
        touched_nets.discard("")
        for item in root.children():
            if item.name not in ("segment", "arc", "via"):
                continue
            net = item.child("net")
            if net is None or not net.atoms():
                continue
            v = net.atoms()[0]
            name = str(v) if isinstance(v, QStr) else number_to_name.get(str(v), str(v))
            if strip_all or name in touched_nets:
                s, e = _line_span(text, item.start, item.end)
                edits.append((s, e, ""))
                removed += 1
                if name not in cleared:
                    cleared.append(name)

    pieces, pos = [], 0
    for s, e, rep in sorted(edits, key=lambda t: t[0]):
        pieces += [text[pos:s], rep]
        pos = e
    pieces.append(text[pos:])
    out = "".join(pieces)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(out, encoding="utf-8")
    return WriteInfo(dst, sorted(moved), sorted(rotated), removed, sorted(cleared))
