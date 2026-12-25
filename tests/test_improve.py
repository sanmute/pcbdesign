from pathlib import Path

import bench
import improve


def result(unconnected=0, track=1000.0, errors=None):
    return {"unconnected": unconnected, "errors": errors or {}, "vias": 0, "track_mm": track}


def test_a_candidate_must_be_as_connected_add_no_errors_and_be_shorter():
    base = result(unconnected=1, track=1000.0, errors={"clearance": 1})
    assert improve.rejection(base, result(1, 900.0, {"clearance": 1}), 5) is None
    assert "unconnected" in improve.rejection(base, result(2, 500.0), 5)
    assert "shorting_items" in improve.rejection(base, result(0, 500.0, {"shorting_items": 1}), 5)
    assert "shorter" in improve.rejection(base, result(0, 970.0), 5)
    assert "routing failed" in improve.rejection(base, {"failed": "x"}, 5)


def run_improve(tmp_path, monkeypatch, routed):
    source = tmp_path / "src" / "my.kicad_pcb"
    source.parent.mkdir()
    source.write_text("original with my own routing")

    def fake_place(board, config, work, args):
        candidate = work / "place" / "board_candidate.kicad_pcb"
        candidate.parent.mkdir(parents=True)
        candidate.write_text("candidate")
        return {"verdict": "ACCEPTED", "moved": 3, "candidate": candidate}

    def fake_route(board, out, args):
        out.mkdir(parents=True)  # .../route_original/run1 or .../candidateN/route/run1
        name = "original" if out.parent.name == "route_original" else out.parent.parent.name
        (out / "routed.kicad_pcb").write_text(f"routed {name}")
        return routed[name]

    monkeypatch.setattr(bench, "make_config", lambda board, seed: {"seed": seed})
    monkeypatch.setattr(bench, "place", fake_place)
    monkeypatch.setattr(bench, "route", fake_route)
    out = tmp_path / "out"
    assert improve.main([str(source), "--out", str(out), "--freerouting", "fr"]) == 0
    return (out / "best.kicad_pcb").read_text(), (out / "report.md").read_text()


def test_the_shortest_winner_is_handed_over(tmp_path, monkeypatch):
    best, report = run_improve(tmp_path, monkeypatch, {
        "original": result(track=1000.0), "candidate1": result(track=900.0),
        "candidate2": result(track=800.0), "candidate3": result(unconnected=1, track=500.0)})
    assert best == "routed candidate2"
    assert "Chose placement 2" in report


def test_without_a_winner_the_input_file_comes_back_unchanged(tmp_path, monkeypatch):
    best, report = run_improve(tmp_path, monkeypatch, {
        "original": result(track=1000.0), "candidate1": result(track=1100.0),
        "candidate2": result(track=990.0), "candidate3": {"failed": "Freerouting ran out of time"}})
    assert best == "original with my own routing"
    assert "Kept your file" in report
