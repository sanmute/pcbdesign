import json

import bench

BOARD = """(kicad_pcb
 (footprint "Package:SOIC" (at 10 10) (property "Reference" "U1") (pad "1" smd rect (at 0 0) (net 1 "+5V")))
 (footprint "Capacitor:C_0402" (at 13 10) (property "Reference" "C1")
  (pad "1" smd rect (at 0 0) (net 1 "+5V")) (pad "2" smd rect (at 1 0) (net 2 "GND")))
 (footprint "Connector:USB_C" (at 0 0) (property "Reference" "X1"))
 (segment (start 0 0) (end 3 4)) (via (at 0 0)))
"""


def test_auto_config_fixes_connectors_and_pairs_the_capacitor(tmp_path):
    board = tmp_path / "b.kicad_pcb"
    board.write_text(BOARD)
    config = bench.make_config(board, 3)
    assert config["fixed_parts"] == ["X1"]
    assert config["proximity"] == [{"part": "C1", "to": "U1", "max_mm": 5.0}]
    assert bench.measure(board) == {"track_mm": 5.0, "vias": 1}


def test_bench_records_each_board_and_resumes(tmp_path, monkeypatch):
    calls = []

    def fake(source, work, args):
        calls.append(source)
        work.mkdir(parents=True)
        same = {"unconnected": 0, "errors": {}, "vias": 2}
        return {"board": source.stem, "placement": "seed 7: ACCEPTED",
                "original": {"runs": [{**same, "track_mm": 200.0}]},
                "placed": {"runs": [{**same, "track_mm": 150.0}]}}

    monkeypatch.setattr(bench, "bench_board", fake)
    argv = [str(tmp_path / "a.kicad_pcb"), "--out", str(tmp_path / "out"), "--freerouting", "fr"]
    bench.main(argv)
    bench.main(argv)
    assert len(calls) == 1
    assert "-25%" in (tmp_path / "out" / "results.md").read_text()


def test_copper_text_is_a_keepout_and_silk_text_is_not():
    from pcb_place import board as B
    root = B.parse('(kicad_pcb (gr_text "PWR ON" (at 10 20) (layer "F.Cu") (effects (font (size 2 1.5))))'
                   ' (gr_text "label" (at 50 50) (layer "F.SilkS")))')
    boxes = B.read_keepouts(root)
    assert len(boxes) == 1
    x0, y0, x1, y1 = boxes[0]
    assert (round(x0, 2), round(x1, 2)) == (5.5, 14.5)
    assert y0 < 20 < y1


def test_no_new_overlap_keeps_every_pair_legal():
    import numpy as np
    from pcb_place import board as B
    from pcb_place.anneal import anneal
    from pcb_place.objective import Objective

    def part(ref, x, net, fixed=False):
        return B.Part(ref=ref, footprint="f", x=x, y=10.0, rot=0.0, side="top", fixed=fixed, fixed_reason="",
                      pad_local=np.array([[0.0, 0.0]]), pad_net=[net], pad_pin=["1"],
                      court_local=(-1.0, -1.0, 1.0, 1.0), court_source="courtyard")

    board = B.Board(path=None, parts=[part("A", 5.0, 0, True), part("B", 25.0, 0)], nets=["n"],
                    outline=(0.0, 0.0, 40.0, 20.0), outline_rectangular=True, load_route="test", warnings=[])
    config = {"seed": 1, "no_new_overlap": True, "courtyard_spacing_mm": 0.25,
              "weights": {"hpwl": 1000.0, "overlap": 1.0, "outside": 50.0, "thermal": 0.0},
              "anneal": {"max_iterations": 3000, "stall_iterations": 3000, "t_start": 5.0, "log_every": 10**9}}
    result = anneal(board, config, log=lambda _: None)
    obj = Objective(board, config)
    terms = obj.full(result.best)
    assert terms.overlap <= 1e-6 and terms.hpwl < 20.0


def test_repeated_runs_show_middle_and_range_and_resume(tmp_path, monkeypatch):
    lengths = iter([1000.0, 1300.0, 1100.0])
    monkeypatch.setattr(bench, "route", lambda board, out, args: (
        out.mkdir(parents=True), {"unconnected": 0, "errors": {}, "vias": 1, "track_mm": next(lengths)})[1])
    args = type("A", (), {"runs": 3})()
    first = bench.route_runs(tmp_path / "b", tmp_path / "r", args)
    assert bench.route_runs(tmp_path / "b", tmp_path / "r", args) == first
    assert "1.10 (1.00 to 1.30) m" in bench.cell(first)
    near = {"runs": [{"unconnected": 0, "track_mm": 1050.0}]}
    assert bench.change({"original": first, "placed": near}) == "-5% (within router noise)"
