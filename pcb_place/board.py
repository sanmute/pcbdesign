"""Board model and loaders.

Two load routes, tried in order:

1. pcbnew (KiCad Python API) if it imports cleanly in this interpreter.
2. kicad-cli: `pcb export pos` for footprint position, rotation and side, and
   `pcb export ipcd356` for pad positions with their nets.

Both routes read courtyards and the Edge.Cuts outline from the .kicad_pcb
S-expression, because neither kicad-cli export carries them.

Coordinates are board coordinates: mm, Y pointing down, rotation in degrees
counter-clockwise as seen from the top, exactly as stored in the file.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np

from . import kicad
from .sexpr import Node, fnum, parse


class BoardError(RuntimeError):
    pass


@dataclass
class Part:
    ref: str
    footprint: str  # footprint name without library, used to find swap partners
    x: float
    y: float
    rot: float
    side: str  # "top" or "bottom"
    fixed: bool
    fixed_reason: str
    pad_local: np.ndarray  # (k, 2) pad centres in the footprint frame
    pad_net: list[int]  # net index for each row of pad_local
    pad_pin: list[str]  # pad number for each row of pad_local
    court_local: tuple[float, float, float, float]  # xmin, ymin, xmax, ymax in footprint frame
    court_source: str  # "courtyard" or "pads"
    through_hole: bool = False  # has pads that reach the other side
    all_pads: np.ndarray | None = None  # every pad, netted or not


@dataclass
class Board:
    path: Path
    parts: list[Part]
    nets: list[str]
    outline: tuple[float, float, float, float]  # Edge.Cuts bounding box
    outline_rectangular: bool
    load_route: str
    warnings: list[str] = field(default_factory=list)
    keepouts: list[tuple[float, float, float, float]] = field(default_factory=list)
    pad_keepouts: list[tuple[float, float, float, float]] = field(default_factory=list)  # copper text

    def index(self, ref: str) -> int:
        for i, p in enumerate(self.parts):
            if p.ref == ref:
                return i
        raise KeyError(ref)


# ---------------------------------------------------------------- geometry


def rotate(local: np.ndarray, deg: float) -> np.ndarray:
    """Rotate footprint-frame vectors into board orientation (Y down, CCW on screen)."""
    t = math.radians(deg)
    c, s = math.cos(t), math.sin(t)
    if abs(c) < 1e-12:
        c = 0.0
    if abs(s) < 1e-12:
        s = 0.0
    local = np.asarray(local, dtype=float).reshape(-1, 2)
    return np.column_stack((c * local[:, 0] + s * local[:, 1], -s * local[:, 0] + c * local[:, 1]))


def rotated_bbox(b: tuple[float, float, float, float], deg: float) -> tuple[float, float, float, float]:
    corners = np.array([[b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]]])
    r = rotate(corners, deg)
    return (r[:, 0].min(), r[:, 1].min(), r[:, 0].max(), r[:, 1].max())


def _xy(node: Node | None) -> tuple[float, float]:
    if node is None:
        raise BoardError("malformed shape: missing coordinate")
    a = node.atoms()
    return fnum(a[0]), fnum(a[1])


def _arc_points(p0, pm, p1) -> list[tuple[float, float]]:
    """Endpoints of a 3-point arc plus any axis extremes it sweeps through."""
    (x1, y1), (x2, y2), (x3, y3) = p0, pm, p1
    d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-12:
        return [p0, pm, p1]
    ux = ((x1**2 + y1**2) * (y2 - y3) + (x2**2 + y2**2) * (y3 - y1) + (x3**2 + y3**2) * (y1 - y2)) / d
    uy = ((x1**2 + y1**2) * (x3 - x2) + (x2**2 + y2**2) * (x1 - x3) + (x3**2 + y3**2) * (x2 - x1)) / d
    r = math.hypot(x1 - ux, y1 - uy)

    def ang(p):
        return math.atan2(p[1] - uy, p[0] - ux) % (2 * math.pi)

    a0, am, a1 = ang(p0), ang(pm), ang(p1)

    def between(a, lo, hi):  # a on the CCW sweep lo -> hi
        return (a - lo) % (2 * math.pi) <= (hi - lo) % (2 * math.pi)

    lo, hi = (a0, a1) if between(am, a0, a1) else (a1, a0)
    pts = [p0, pm, p1]
    for k in range(4):
        a = k * math.pi / 2
        if between(a, lo, hi):
            pts.append((ux + r * math.cos(a), uy + r * math.sin(a)))
    return pts


def _old_arc_points(node: Node) -> list[tuple[float, float]]:
    """KiCad 5 arcs: start is the centre, end is the arc start, angle is the sweep in degrees."""
    cx, cy = _xy(node.child("start"))
    x0, y0 = _xy(node.child("end"))
    sweep = fnum(node.child("angle").atoms()[0])
    dx, dy = x0 - cx, y0 - cy

    def rot(deg: float) -> tuple[float, float]:
        t = math.radians(deg)
        c, sn = math.cos(t), math.sin(t)
        return (cx + dx * c - dy * sn, cy + dx * sn + dy * c)

    return _arc_points((x0, y0), rot(sweep / 2), rot(sweep))


def _shape_points(node: Node, prefix: str) -> list[tuple[float, float]]:
    kind = node.name[len(prefix):]
    if kind in ("line", "rect"):
        return [_xy(node.child("start")), _xy(node.child("end"))]
    if kind == "circle":
        cx, cy = _xy(node.child("center"))
        ex, ey = _xy(node.child("end"))
        r = math.hypot(ex - cx, ey - cy)
        return [(cx - r, cy - r), (cx + r, cy + r)]
    if kind == "arc":
        if node.child("mid") is None and node.child("angle") is not None:
            return _old_arc_points(node)
        return _arc_points(_xy(node.child("start")), _xy(node.child("mid")), _xy(node.child("end")))
    if kind == "poly":
        pts = node.child("pts")
        return [_xy(p) for p in pts.children("xy")] if pts else []
    return []


def _layer(node: Node) -> str | None:
    l = node.child("layer")
    return str(l.atoms()[0]) if l and l.atoms() else None


# ---------------------------------------------------------------- outline


def read_outline(root: Node, path: Path) -> tuple[tuple[float, float, float, float], bool]:
    shapes = [n for n in root.children() if n.name.startswith("gr_") and _layer(n) == "Edge.Cuts"]
    if not shapes:
        raise BoardError(
            f"{path.name}: no board outline found on the Edge.Cuts layer. "
            "Draw a closed outline on Edge.Cuts in the PCB editor; it defines the placement area."
        )
    pts = [p for s in shapes for p in _shape_points(s, "gr_")]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    bbox = (min(xs), min(ys), max(xs), max(ys))
    if bbox[2] - bbox[0] <= 0 or bbox[3] - bbox[1] <= 0:
        raise BoardError(f"{path.name}: Edge.Cuts outline has zero area")
    return bbox, _is_rectangle(shapes, bbox)


def _is_rectangle(shapes: list[Node], bbox) -> bool:
    eps = 1e-4
    x0, y0, x1, y1 = bbox
    if len(shapes) == 1 and shapes[0].name == "gr_rect":
        return True
    if len(shapes) == 1 and shapes[0].name == "gr_poly":
        pts = _shape_points(shapes[0], "gr_")
        return len(pts) == 4 and all(
            (abs(x - x0) < eps or abs(x - x1) < eps) and (abs(y - y0) < eps or abs(y - y1) < eps)
            for x, y in pts
        )
    if all(s.name == "gr_line" for s in shapes):
        total = 0.0
        for s in shapes:
            (ax, ay), (bx, by) = _shape_points(s, "gr_")
            on_vertical_edge = abs(ax - bx) < eps and any(abs(ax - e) < eps for e in (x0, x1))
            on_horizontal_edge = abs(ay - by) < eps and any(abs(ay - e) < eps for e in (y0, y1))
            if not (on_vertical_edge or on_horizontal_edge):
                return False
            total += math.hypot(bx - ax, by - ay)
        return abs(total - 2 * ((x1 - x0) + (y1 - y0))) < 1e-3
    return False


# ---------------------------------------------------------------- footprints (S-expression)


@dataclass
class _FpInfo:
    ref: str
    footprint: str
    x: float
    y: float
    rot: float
    side: str
    locked: bool
    courtyard: tuple[float, float, float, float] | None
    pad_bbox: tuple[float, float, float, float] | None
    through_hole: bool = False


def _footprint_ref(fp: Node) -> str | None:
    for p in fp.children("property"):
        a = p.atoms()
        if len(a) >= 2 and a[0] == "Reference":
            return str(a[1])
    for t in fp.children("fp_text"):
        a = t.atoms()
        if len(a) >= 2 and a[0] == "reference":
            return str(a[1])
    return None


def read_footprints(root: Node) -> dict[str, _FpInfo]:
    out: dict[str, _FpInfo] = {}
    for fp in [*root.children("footprint"), *root.children("module")]:
        ref = _footprint_ref(fp)
        if not ref:
            continue
        lib_id = str(fp.atoms()[0]) if fp.atoms() else ""
        at = fp.child("at").atoms()
        locked_node = fp.child("locked")
        locked = "locked" in fp.atoms() or (locked_node is not None and
                                             (not locked_node.atoms() or locked_node.atoms()[0] == "yes"))
        layer = _layer(fp) or "F.Cu"
        court_pts = [p for c in fp.children()
                     if c.name.startswith("fp_") and _layer(c) in ("F.CrtYd", "B.CrtYd")
                     for p in _shape_points(c, "fp_")]
        pad_pts = []
        for pad in fp.children("pad"):
            pa, sz = pad.child("at"), pad.child("size")
            if pa is None or sz is None:
                continue
            px, py = fnum(pa.atoms()[0]), fnum(pa.atoms()[1])
            h = max(fnum(sz.atoms()[0]), fnum(sz.atoms()[1])) / 2
            pad_pts += [(px - h, py - h), (px + h, py + h)]

        def bbox(pts):
            if not pts:
                return None
            return (min(p[0] for p in pts), min(p[1] for p in pts),
                    max(p[0] for p in pts), max(p[1] for p in pts))

        out[ref] = _FpInfo(
            ref=ref, footprint=lib_id.split(":")[-1],
            x=fnum(at[0]), y=fnum(at[1]), rot=(fnum(at[2]) if len(at) > 2 else 0.0) % 360.0,
            side="bottom" if layer == "B.Cu" else "top", locked=locked,
            courtyard=bbox(court_pts), pad_bbox=bbox(pad_pts),
            through_hole=any("thru_hole" in [str(a) for a in pad.atoms()]
                             or "np_thru_hole" in [str(a) for a in pad.atoms()]
                             for pad in fp.children("pad")),
        )
    return out


def read_keepouts(root: Node) -> list[tuple[float, float, float, float]]:
    """Bounding boxes of zones that forbid footprints (KiCad keepout rule areas)."""
    out = []
    containers = [root, *root.children("footprint"), *root.children("module")]
    for z in [z for c in containers for z in c.children("zone")]:
        ko = z.child("keepout")
        if ko is None:
            continue
        fp = ko.child("footprints")
        if fp is None or not fp.atoms() or fp.atoms()[0] != "not_allowed":
            continue
        poly = z.child("polygon")
        pts_node = poly.child("pts") if poly is not None else None
        if pts_node is None:
            continue
        pts = [_xy(xy) for xy in pts_node.children("xy")]
        if not pts:
            continue
        out.append((min(p[0] for p in pts), min(p[1] for p in pts),
                    max(p[0] for p in pts), max(p[1] for p in pts)))
    return out


def copper_text_boxes(root: Node, on: str | None = None) -> list[tuple[float, float, float, float]]:
    """Approximate bounding boxes of board-level text on copper, which parts must not cover."""
    out = []
    for t in root.children("gr_text"):
        layer, at, effects = t.child("layer"), t.child("at"), t.child("effects")
        if layer is None or at is None or not layer.atoms() or not layer.atoms()[0].endswith(".Cu"):
            continue
        if on is not None and layer.atoms()[0] != on:
            continue
        font = effects.child("font") if effects is not None else None
        size = font.child("size") if font is not None else None
        h, w = (float(v) for v in size.atoms()[:2]) if size is not None else (1.0, 1.0)
        lines = (t.atoms()[0] if t.atoms() else "").split("\\n")
        length = max(len(line) for line in lines) * w
        height = len(lines) * h * 1.6
        values = [float(v) for v in at.atoms()[:3]]
        x, y, deg = values[0], values[1], values[2] if len(values) > 2 else 0.0
        justify = effects.child("justify") if effects is not None else None
        flags = justify.atoms() if justify is not None else []
        x0 = 0.0 if "left" in flags else -length if "right" in flags else -length / 2
        if "mirror" in flags:
            x0 = -x0 - length
        a = math.radians(deg)
        corners = [(x + cx * math.cos(a) + cy * math.sin(a), y - cx * math.sin(a) + cy * math.cos(a))
                   for cx in (x0, x0 + length) for cy in (-height / 2, height / 2)]
        xs, ys = [c[0] for c in corners], [c[1] for c in corners]
        out.append((min(xs), min(ys), max(xs), max(ys)))
    return out


# ---------------------------------------------------------------- load routes


def _load_pcbnew(path: Path) -> tuple[list[kicad.PosRow], list[kicad.PadRow]]:
    import pcbnew  # noqa: F401  (raises ImportError when unavailable)

    b = pcbnew.LoadBoard(str(path))
    pos, pads = [], []
    for fp in b.GetFootprints():
        p = fp.GetPosition()
        side = "bottom" if fp.IsFlipped() else "top"
        pos.append(kicad.PosRow(ref=fp.GetReference(), value=fp.GetValue(), package=str(fp.GetFPID().GetLibItemName()),
                                x=pcbnew.ToMM(p.x), y=pcbnew.ToMM(p.y),
                                rot=fp.GetOrientationDegrees() % 360.0, side=side))
        for pad in fp.Pads():
            q = pad.GetPosition()
            net = pad.GetNetname() or "N/C"
            pads.append(kicad.PadRow(net=net, ref=fp.GetReference(), pin=pad.GetNumber(),
                                     x=pcbnew.ToMM(q.x), y=pcbnew.ToMM(q.y), access=side))
    return pos, pads


def _load_kicad_cli(path: Path, cli: str) -> tuple[list[kicad.PosRow], list[kicad.PadRow]]:
    return kicad.export_positions(cli, path), kicad.export_ipcd356(cli, path)


def pad_places(root: Node) -> dict[str, list[tuple[float, float]]]:
    """Reference -> absolute position of every pad, as the board file has it."""
    out = {}
    for fp in [*root.children("footprint"), *root.children("module")]:
        ref = next((str(p.atoms()[1]) for p in fp.children("property") if str(p.atoms()[0]) == "Reference"), None)
        ref = next((str(t.atoms()[1]) for t in fp.children("fp_text") if str(t.atoms()[0]) == "reference"), ref)
        if ref is None:
            continue
        x, y, deg = _at(fp)
        c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
        out[ref] = [(x + px * c + py * s, y - px * s + py * c)
                    for px, py, _ in (_at(pad) for pad in fp.children("pad"))]
    return out


def _at(node: Node) -> tuple[float, float, float]:
    at = node.child("at").atoms()
    angle = fnum(at[2]) if len(at) > 2 and at[2] not in ("locked", "unlocked") else 0.0
    return fnum(at[0]), fnum(at[1]), angle


def restore_refs(pads: list[kicad.PadRow], places: dict) -> list[kicad.PadRow]:
    """IPC-D-356 cuts references to 6 characters; give each pad its full one back.

    places is pad_places() of the same board file: among the references sharing
    those 6 characters, the pad belongs to the one that has a pad at that spot.
    """
    short: dict[str, list[str]] = {}
    for ref in places:
        short.setdefault(ref[:6], []).append(ref)

    def gap(ref: str, pad: kicad.PadRow) -> float:
        return min((math.hypot(pad.x - x, pad.y - y) for x, y in places[ref]), default=math.inf)

    out = []
    for pad in pads:
        same = short.get(pad.ref[:6], [])
        if len(pad.ref) >= 6 and same:
            pad = replace(pad, ref=min(same, key=lambda r: gap(r, pad)))
        out.append(pad)
    return out


def check_pads(pads: list[kicad.PadRow], places: dict) -> None:
    """Stop if the exported pads are not where the board file has them; moving parts would be nonsense."""
    off = [p for p in pads if p.ref in places
           and not any(math.hypot(p.x - x, p.y - y) < 0.01 for x, y in places[p.ref])]
    if off:
        raise BoardError(f"{len(off)} of {len(pads)} exported pads are not on a pad of their part "
                         f"(first: {off[0].ref} pin {off[0].pin}); refusing to place this board")


def load_board(path: str | Path, config: dict) -> Board:
    path = Path(path)
    if not path.is_file():
        raise BoardError(f"board file not found: {path}")
    root = parse(path.read_text(encoding="utf-8"))
    if root.name != "kicad_pcb":
        raise BoardError(f"{path.name} is not a KiCad board (root is {root.name!r})")

    outline, rectangular = read_outline(root, path)
    fps = read_footprints(root)
    warnings: list[str] = []
    if not rectangular:
        warnings.append("Edge.Cuts outline is not a rectangle; its bounding box is used as the "
                        "placement area, so parts may end up outside the real outline.")

    try:
        pos, pads = _load_pcbnew(path)
        route = "pcbnew"
    except ImportError as e:
        cli = kicad.find_kicad_cli(config.get("kicad_cli"))
        pos, pads = _load_kicad_cli(path, cli)
        route = f"kicad-cli ({kicad.version(cli)}); pcbnew not importable: {e}"
        places = pad_places(root)
        pads = restore_refs(pads, places)
        check_pads(pads, places)

    board = _build(path, outline, rectangular, route, fps, pos, pads, config, warnings)
    board.keepouts = read_keepouts(root)
    board.pad_keepouts = copper_text_boxes(root, "F.Cu")
    return board


def _build(path, outline, rectangular, route, fps, pos, pads, config, warnings) -> Board:
    fixed_cfg = set(config.get("fixed_parts", []))
    ignore_nets = set(config.get("ignore_nets", []))
    margin = float(config.get("default_courtyard_margin_mm", 0.25))

    pos_by_ref = {r.ref: r for r in pos}
    pads_by_ref: dict[str, list[kicad.PadRow]] = {}
    for pr in pads:
        pads_by_ref.setdefault(pr.ref, []).append(pr)

    net_names = sorted({pr.net for pr in pads if pr.net not in ("N/C", "") and pr.net not in ignore_nets})
    net_index = {n: i for i, n in enumerate(net_names)}

    unknown = sorted(set(pads_by_ref) - set(fps))
    if unknown:
        raise BoardError(f"pad records name footprints not found in the board file: {', '.join(unknown)}")

    parts: list[Part] = []
    for ref, info in fps.items():
        row = pos_by_ref.get(ref)
        fixed_reason = ""
        if row is None:
            x, y, rot, side = info.x, info.y, info.rot, info.side
            fixed_reason = "not in position export"
            warnings.append(f"{ref}: not in the position export (excluded from pos files?); kept fixed.")
        else:
            x, y, rot, side = row.x, row.y, row.rot, row.side
            if abs(x - info.x) > 1e-3 or abs(y - info.y) > 1e-3:
                warnings.append(f"{ref}: exported position ({x:.4f}, {y:.4f}) differs from file "
                                f"({info.x:.4f}, {info.y:.4f}); using the file value.")
                x, y = info.x, info.y
        if not fixed_reason:
            if info.locked:
                fixed_reason = "locked"
            elif ref in fixed_cfg:
                fixed_reason = "fixed_parts in config"
            elif side == "bottom":
                fixed_reason = "bottom side (not optimised in stage 1)"

        every = pads_by_ref.get(ref, [])
        all_pads = rotate(np.array([[p.x - x, p.y - y] for p in every]), -rot) if every else np.zeros((0, 2))
        prs = [p for p in every if p.net in net_index]
        if prs:
            rel = np.array([[p.x - x, p.y - y] for p in prs])
            pad_local = rotate(rel, -rot)
        else:
            pad_local = np.zeros((0, 2))

        if info.courtyard is not None:
            court, src = info.courtyard, "courtyard"
            if info.pad_bbox is not None:  # some courtyards are narrower than the pads
                c, b = court, info.pad_bbox
                court = (min(c[0], b[0]), min(c[1], b[1]), max(c[2], b[2]), max(c[3], b[3]))
        elif info.pad_bbox is not None:
            b = info.pad_bbox
            court, src = (b[0] - margin, b[1] - margin, b[2] + margin, b[3] + margin), "pads"
            warnings.append(f"{ref}: no courtyard; using pad extents + {margin} mm.")
        else:
            court, src = (-margin, -margin, margin, margin), "pads"
            warnings.append(f"{ref}: no courtyard and no pads; using a {2 * margin} mm square.")

        parts.append(Part(
            ref=ref, footprint=info.footprint, x=x, y=y, rot=rot, side=side,
            fixed=bool(fixed_reason), fixed_reason=fixed_reason,
            pad_local=pad_local, pad_net=[net_index[p.net] for p in prs], pad_pin=[p.pin for p in prs],
            court_local=court, court_source=src, through_hole=info.through_hole, all_pads=all_pads,
        ))

    missing_hot = [r for r in config.get("hot_parts", []) if r not in fps]
    if missing_hot:
        warnings.append(f"hot_parts not on the board: {', '.join(missing_hot)}")

    return Board(path=path, parts=parts, nets=net_names, outline=outline,
                 outline_rectangular=rectangular, load_route=route, warnings=warnings)
