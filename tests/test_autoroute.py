import json
import shutil

from pcb_place import autoroute, kicad


def result(errors, unconnected, warnings=0):
    return kicad.DrcResult(errors, sum(errors.values()), warnings, unconnected, "")


def test_better_needs_progress_and_no_regression():
    before = result({"starved_thermal": 2}, 2)
    assert autoroute.better(before, result({"starved_thermal": 2}, 1))
    assert not autoroute.better(before, result({"starved_thermal": 2}, 2))
    assert not autoroute.better(before, result({"clearance": 1}, 0))
    assert not autoroute.better(before, result({"starved_thermal": 1}, 2, warnings=1))


def pad(x, y):
    return {"net": "/GND", "x": x, "y": y, "layers": ["F.Cu"], "track": 0.25, "via": 0.6,
            "drill": 0.3, "narrow": 0.2}


def test_candidates_start_straight_and_respect_pad_width():
    first = autoroute.candidates([pad(0, 0), pad(2, 1)])[0]
    assert first == [{"type": "track", "net": "/GND", "start": [0, 0], "end": [2, 1],
                      "width": 0.2, "layer": "F.Cu"}]


def test_repair_keeps_only_the_proven_fix(tmp_path, monkeypatch):
    routed = tmp_path / "routed.kicad_pcb"
    routed.write_text("0")
    applied = []

    def fake_bridge(python, work, request):
        if request["op"] == "describe":
            return {"a": pad(0, 0), "b": pad(2, 1)}
        applied.append(request["additions"])
        shutil.copy(routed, request["out"])
        open(request["out"], "w").write(str(len(applied)))

    def fake_check(cli, board):
        if board.read_text() in ("0", "1"):
            bad = {"type": "unconnected_items", "items": [{"uuid": "a"}, {"uuid": "b"}]}
            return result({}, 1), {"unconnected_items": [bad]}
        return result({}, 0), {}

    monkeypatch.setattr(autoroute, "bridge", fake_bridge)
    monkeypatch.setattr(autoroute, "check", fake_check)
    fixed, left = autoroute.repair("py", "cli", routed, tmp_path, 10)
    assert [f["tries"] for f in fixed] == [2] and left == []
    assert routed.read_text() == "2"


def test_escapes_are_locked_and_leave_the_footprint_first():
    stuck = {**pad(0, 0), "centre": [0, 4], "neighbours": [{"x": 1, "y": 0, "layers": ["F.Cu"]}]}
    first = autoroute.escapes(stuck)[0]
    assert [a["type"] for a in first] == ["track", "via"]
    assert first[1]["at"] == [0.0, -1.2] and all(a["lock"] for a in first)


def test_retry_keeps_first_routing_unless_second_is_better(tmp_path, monkeypatch):
    routed = tmp_path / "routed.kicad_pcb"
    second = tmp_path / "second.kicad_pcb"
    monkeypatch.setattr(autoroute, "preconnect", lambda *a: (tmp_path / "pre", 1))
    monkeypatch.setattr(autoroute, "route", lambda *a: second)
    monkeypatch.setattr(autoroute, "repair", lambda *a: ([], []))
    monkeypatch.setattr(autoroute, "check", lambda cli, b: (result({}, int(b.read_text())), {}))
    for new, expected in (("2", "1"), ("0", "0")):
        routed.write_text("1")
        second.write_text(new)
        autoroute.retry_stuck("py", "cli", "fr", routed, routed, [], tmp_path, 1, 1)
        assert routed.read_text() == expected


def test_strip_tracks_keeps_locked_copper(tmp_path):
    board = tmp_path / "b.kicad_pcb"
    board.write_text('(kicad_pcb (segment (net "a")) (via (locked yes)) (arc (net "a")) (footprint "f"))')
    assert autoroute.strip_tracks(board) == 2
    text = board.read_text()
    assert "(segment" not in text and "(arc" not in text and "(via (locked yes))" in text and "footprint" in text


def test_netclasses_are_raised_and_two_layer_planes_opened(tmp_path):
    board = tmp_path / "b.kicad_pcb"
    board.write_text('(kicad_pcb (layers (0 "F.Cu" power "top") (2 "B.Cu" signal)))')
    pro = {"board": {"design_settings": {"rules": {"min_track_width": 0.3, "min_via_diameter": 1.5}}},
           "net_settings": {"classes": [{"name": "Default", "track_width": 0.2, "via_diameter": 0.6}]}}
    board.with_suffix(".kicad_pro").write_text(json.dumps(pro))
    assert len(autoroute.raise_netclasses(board)) == 2
    assert autoroute.board_rules(board)["min_track_width"] == 0.3
    assert autoroute.open_layers(board) == 1 and '"F.Cu" signal "top"' in board.read_text()


def test_inner_layer_planes_are_left_alone(tmp_path):
    board = tmp_path / "b.kicad_pcb"
    text = '(kicad_pcb (layers (0 "F.Cu" signal) (4 "In1.Cu" power) (2 "B.Cu" signal)))'
    board.write_text(text)
    assert autoroute.open_layers(board) == 0 and board.read_text() == text


def test_stripping_removes_teardrops_but_keeps_other_zones(tmp_path):
    from pcb_place import autoroute
    board = tmp_path / "b.kicad_pcb"
    board.write_text('(kicad_pcb (segment (start 0 0) (end 1 1))'
                     ' (zone (net 1) (attr (teardrop (type padvia))) (polygon))'
                     ' (zone (net 2) (polygon)))')
    assert autoroute.strip_tracks(board) == 2
    text = board.read_text()
    assert "teardrop" not in text and "(zone (net 2)" in text


def test_router_input_drops_pours_and_keeps_tracks_off_copper_text(tmp_path):
    from pcb_place import autoroute
    board, dsn = tmp_path / "b.kicad_pcb", tmp_path / "b.dsn"
    board.write_text('(kicad_pcb (layers (0 "F.Cu" signal "top_layer") (31 "B.Cu" signal))'
                     ' (gr_text "HI" (at 10 20) (layer "F.Cu")))')
    dsn.write_text('(pcb b (structure\n    (layer top_layer)\n    (boundary)\n'
                   '    (plane GND (polygon B.Cu 0 1 2 (window (polygon B.Cu 0 3 4))))\n  ))')
    assert len(autoroute.adjust_dsn(dsn, board)) == 2
    text = dsn.read_text()
    assert "(plane" not in text and "window" not in text
    assert text.index("(layer top_layer)") < text.index('(keepout "" (polygon top_layer 0') < text.index("(boundary")
    assert text.count("(") == text.count(")")
