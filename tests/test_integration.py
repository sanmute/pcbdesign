"""End-to-end tests that need kicad-cli; skipped when it is not installed."""
import hashlib
import json

from pcb_place import kicad
from pcb_place.board import load_board
from pcb_place.objective import State
from pcb_place.verify import reload_check, verify
from pcb_place.writer import write_candidate
from run_placement import main


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_cli_same_seed_same_output_and_original_untouched(tmp_path, kicad_cli, repo_board, config):
    config["hot_parts"] = ["U2", "Q1"]
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps(config))
    before = _sha(repo_board)
    outs = []
    for name in ("run1", "run2"):
        out = tmp_path / name
        assert main(["--board", str(repo_board), "--config", str(cfg), "--out", str(out)]) == 0
        for f in ("board_candidate.kicad_pcb", "report.json", "report.md"):
            assert (out / f).is_file()
        outs.append(out)
    assert _sha(repo_board) == before
    for f in ("board_candidate.kicad_pcb", "report.json", "report.md"):
        assert (outs[0] / f).read_bytes() == (outs[1] / f).read_bytes(), f
    rep = json.loads((outs[0] / "report.json").read_text())
    for key in ("hpwl_before_mm", "hpwl_after_mm", "moves_accepted", "drc_errors_before",
                "drc_errors_after", "seed"):
        assert key in rep
    assert rep["seed"] == config["seed"]
    assert rep["hpwl_after_mm"] <= rep["hpwl_before_mm"]


def test_candidate_that_adds_drc_errors_is_rejected(tmp_path, kicad_cli, repo_board, config):
    board = load_board(repo_board, config)
    state = State.from_board(board)
    a, b = board.index("R1"), board.index("C1")
    state.x[a], state.y[a] = state.x[b] + 0.5, state.y[b]  # R1 on top of C1
    candidate = tmp_path / "bad.kicad_pcb"
    write_candidate(repo_board, candidate, board, state, config)
    check = verify(kicad_cli, repo_board, candidate, tmp_path, board, state)
    assert not check.accepted
    assert check.drc_after.error_count > check.drc_before.error_count
    assert "courtyards_overlap" in check.added_errors


def test_kicad_cli_exports_agree_with_board_file(kicad_cli, repo_board, config):
    board = load_board(repo_board, config)
    rc = reload_check(kicad_cli, repo_board, board, State.from_board(board))
    assert rc["missing"] == [] and rc["max_pad_error_mm"] < 0.01
    assert board.load_route.startswith(("kicad-cli", "pcbnew"))
    assert kicad.version(kicad_cli)
