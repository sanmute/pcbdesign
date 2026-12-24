import math

from pcb_place.board import _shape_points
from pcb_place.sexpr import parse


def _near(points, target, tol=1e-3):
    return any(math.hypot(x - target[0], y - target[1]) <= tol for x, y in points)


def test_kicad5_arc_endpoints():
    node = parse("(gr_arc (start 117 23.2) (end 119.5 23.2) (angle -90) (layer Edge.Cuts) (width 0.15))")
    pts = _shape_points(node, "gr_")
    assert _near(pts, (119.5, 23.2))
    assert _near(pts, (117.0, 20.7))
