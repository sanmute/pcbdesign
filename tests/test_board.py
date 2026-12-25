import pytest

from pcb_place import board as board_mod
from pcb_place.board import BoardError, load_board, read_outline
from pcb_place.kicad import parse_ipcd356, parse_pos_csv
from pcb_place.sexpr import parse
from run_placement import main

FOOTPRINT = '''
  (footprint "Resistor_SMD:R_0603" (layer "F.Cu") (at 10 10)
    (property "Reference" "R1" (at 0 -1 0) (layer "F.SilkS"))
    (pad "1" smd rect (at -0.8 0) (size 0.8 0.9) (layers "F.Cu") (net "A"))
    (pad "2" smd rect (at 0.8 0) (size 0.8 0.9) (layers "F.Cu") (net "B")))
'''


def _board(tmp_path, outline: str):
    p = tmp_path / "test.kicad_pcb"
    p.write_text(f'(kicad_pcb (version 20260206) (generator "test")\n{FOOTPRINT}{outline})\n')
    return p


def test_board_without_edge_cuts_fails_clearly(tmp_path, config):
    p = _board(tmp_path, '  (gr_line (start 0 0) (end 30 0) (layer "F.SilkS"))\n')
    with pytest.raises(BoardError, match="no board outline found on the Edge.Cuts layer"):
        load_board(p, config)


def test_cli_reports_missing_edge_cuts(tmp_path, capsys):
    p = _board(tmp_path, "")
    cfg = tmp_path / "config.json"
    cfg.write_text('{"seed": 1, "weights": {"hpwl": 1, "overlap": 1, "outside": 1, "thermal": 1}}')
    assert main(["--board", str(p), "--config", str(cfg), "--out", str(tmp_path / "out")]) == 2
    err = capsys.readouterr().err
    assert "test.kicad_pcb: no board outline found on the Edge.Cuts layer" in err


def _outline(text):
    return read_outline(parse(f"(kicad_pcb {text})"), board_mod.Path("x.kicad_pcb"))


def test_rectangle_from_four_lines():
    bbox, rect = _outline(" ".join(
        f'(gr_line (start {a}) (end {b}) (layer "Edge.Cuts"))'
        for a, b in [("0 0", "30 0"), ("30 0", "30 20"), ("30 20", "0 20"), ("0 20", "0 0")]))
    assert bbox == (0, 0, 30, 20) and rect


def test_l_shaped_outline_is_reported_as_not_rectangular():
    pts = ["0 0", "30 0", "30 10", "15 10", "15 20", "0 20", "0 0"]
    bbox, rect = _outline(" ".join(
        f'(gr_line (start {a}) (end {b}) (layer "Edge.Cuts"))' for a, b in zip(pts, pts[1:])))
    assert bbox == (0, 0, 30, 20) and not rect


def test_rounded_corner_outline_bbox_includes_arcs():
    bbox, rect = _outline('(gr_arc (start 0 5) (mid 1.4645 1.4645) (end 5 0) (layer "Edge.Cuts")) '
                          '(gr_line (start 5 0) (end 30 0) (layer "Edge.Cuts"))')
    assert bbox[0] == pytest.approx(0) and bbox[1] == pytest.approx(0) and not rect


def test_loader_builds_parts_from_kicad_cli_rows(tmp_path, config, monkeypatch):
    p = _board(tmp_path, '  (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts"))\n')
    p.write_text(p.read_text().replace("(at 10 10)", "(at 10 10 90)"))  # agree with the rows below
    pos = parse_pos_csv('Ref,Val,Package,PosX,PosY,Rot,Side\n"R1","1k","R_0603",10,-10,90,top\n')
    pads = [board_mod.kicad.PadRow("A", "R1", "1", 10.0, 10.8, "top"),
            board_mod.kicad.PadRow("B", "R1", "2", 10.0, 9.2, "top")]

    def no_pcbnew(path):
        raise ImportError("no pcbnew in test")

    monkeypatch.setattr(board_mod, "_load_pcbnew", no_pcbnew)
    monkeypatch.setattr(board_mod, "_load_kicad_cli", lambda path, cli: (pos, pads))
    monkeypatch.setattr(board_mod.kicad, "find_kicad_cli", lambda c=None: "kicad-cli")
    monkeypatch.setattr(board_mod.kicad, "version", lambda c: "test")
    b = load_board(p, config)
    assert b.load_route.startswith("kicad-cli")
    r1 = b.parts[0]
    assert (r1.x, r1.y, r1.rot) == (10.0, 10.0, 90.0)
    assert r1.pad_local.round(6).tolist() == [[-0.8, 0.0], [0.8, 0.0]]
    assert b.nets == ["A", "B"] and b.outline_rectangular


def test_parse_pos_csv_flips_y():
    rows = parse_pos_csv('Ref,Val,Package,PosX,PosY,Rot,Side\n"C3","1u","C_0603",40,-22,-90,top\n')
    assert (rows[0].x, rows[0].y, rows[0].rot, rows[0].side) == (40.0, 22.0, 270.0, "top")


def test_parse_ipcd356_units_and_aliases():
    text = "\n".join([
        "P  UNITS CUST 0",
        "P  NNAME1     /very/long/hierarchical/net",
        "327+3V3             R1    -1          A01X+011486Y-002362X0315Y0374R000 S2      ",
        "317NNAME1           J1    -2    D0394PA00X+001969Y-008874X0669Y0000R000 S0      ",
        "999",
    ])
    a, b = parse_ipcd356(text)
    assert (a.net, a.ref, a.pin, a.access) == ("+3V3", "R1", "1", "top")
    assert a.x == pytest.approx(29.17444) and a.y == pytest.approx(5.99948)
    assert (b.net, b.ref, b.pin, b.access) == ("/very/long/hierarchical/net", "J1", "2", "both")
