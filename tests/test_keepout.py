from pcb_place.board import read_keepouts
from pcb_place.sexpr import parse

BOARD = """(kicad_pcb
  (zone (layers "F.Cu") (keepout (tracks not_allowed) (footprints not_allowed))
    (polygon (pts (xy 0 0) (xy 10 0) (xy 10 5) (xy 0 5)))))"""


def test_reads_footprint_keepout_rectangle():
    assert read_keepouts(parse(BOARD)) == [(0.0, 0.0, 10.0, 5.0)]


def test_ignores_zones_that_allow_footprints():
    text = BOARD.replace("(footprints not_allowed)", "(footprints allowed)")
    assert read_keepouts(parse(text)) == []
