from pathlib import Path

import numpy as np
import pytest

from pcb_place.board import Board, Part
from pcb_place.objective import State
from pcb_place.writer import write_candidate

SRC = '''(kicad_pcb (version 20260206) (generator "test")
\t(footprint "R_0603" (layer "F.Cu") (at 10 10)
\t\t(property "Reference" "R1" (at 0 -1 0) (layer "F.SilkS"))
\t\t(fp_line (start -1 -0.5) (end 1 -0.5) (layer "F.CrtYd"))
\t\t(pad "1" smd rect (at -0.8 0) (size 0.8 0.9) (net "A"))
\t\t(pad "2" smd rect (at 0.8 0 90) (size 0.8 0.9) (net "B")))
\t(segment (start 9.2 10) (end 5 10) (width 0.25) (layer "F.Cu") (net "A"))
\t(segment (start 1 1) (end 2 2) (width 0.25) (layer "F.Cu") (net "Z"))
\t(gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts"))
)
'''


def _setup(tmp_path):
    src = tmp_path / "board.kicad_pcb"
    src.write_text(SRC)
    part = Part("R1", "R_0603", 10.0, 10.0, 0.0, "top", False, "", np.array([[-0.8, 0], [0.8, 0]]),
                [0, 1], ["1", "2"], (-1, -0.5, 1, 0.5), "courtyard")
    board = Board(src, [part], ["A", "B"], (0, 0, 30, 20), True, "test")
    return src, board


def test_writer_moves_rotates_and_clears_stale_tracks(tmp_path, config):
    src, board = _setup(tmp_path)
    state = State(np.array([12.5]), np.array([7.0]), np.array([90.0]))
    info = write_candidate(src, tmp_path / "out" / "c.kicad_pcb", board, state, config)
    out = info.path.read_text()
    assert "(at 12.5 7 90)" in out
    assert '(property "Reference" "R1" (at 0 -1 90)' in out
    assert '(pad "1" smd rect (at -0.8 0 90)' in out
    assert '(pad "2" smd rect (at 0.8 0 180)' in out
    assert "(fp_line (start -1 -0.5) (end 1 -0.5)" in out
    assert '(net "A"))\n\t(segment' not in out and "(start 9.2 10)" not in out
    assert "(start 1 1) (end 2 2)" in out
    assert info.removed_items == 1 and info.cleared_nets == ["A"]
    assert src.read_text() == SRC


def test_unmoved_board_is_written_unchanged(tmp_path, config):
    src, board = _setup(tmp_path)
    info = write_candidate(src, tmp_path / "c.kicad_pcb", board, State.from_board(board), config)
    assert info.path.read_text() == SRC and info.moved == []


def test_writer_refuses_to_overwrite_original(tmp_path, config):
    src, board = _setup(tmp_path)
    with pytest.raises(ValueError, match="refusing to overwrite"):
        write_candidate(src, src, board, State.from_board(board), config)
