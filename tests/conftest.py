from __future__ import annotations

import copy
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pcb_place.board import Board, Part  # noqa: E402
from pcb_place.kicad import KicadCliError, find_kicad_cli  # noqa: E402

BASE_CONFIG = {
    "seed": 7,
    "weights": {"hpwl": 1.0, "overlap": 50.0, "outside": 50.0, "thermal": 10.0},
    "hot_parts": ["U1", "Q1"],
    "hot_min_distance_mm": 5.0,
    "edge_margin_mm": 0.5,
    "courtyard_spacing_mm": 0.0,
    "fixed_parts": [],
    "ignore_nets": [],
    "anneal": {
        "max_iterations": 4000,
        "stall_iterations": 4000,
        "t_start": "auto",
        "t_end_fraction": 0.001,
        "max_translate_mm": 10.0,
        "min_translate_mm": 0.25,
        "grid_mm": 0.05,
        "log_every": 500,
        "move_probabilities": {"translate": 0.7, "rotate": 0.2, "swap": 0.1},
    },
    "routing": {"remove_tracks_on_moved_nets": True},
    "report": {"moved_threshold_mm": 10.0},
}


@pytest.fixture
def config() -> dict:
    return copy.deepcopy(BASE_CONFIG)


def _two_pin(ref, footprint, x, y, rot, nets, court=(-1.5, -0.75, 1.5, 0.75)):
    return Part(
        ref=ref, footprint=footprint, x=x, y=y, rot=rot, side="top", fixed=False, fixed_reason="",
        pad_local=np.array([[-0.8, 0.0], [0.8, 0.0]]), pad_net=list(nets), pad_pin=["1", "2"],
        court_local=court, court_source="courtyard",
    )


@pytest.fixture
def small_board() -> Board:
    """6 parts, 4 nets, scattered across a 40 x 30 mm outline."""
    # nets: 0 = A, 1 = B, 2 = C, 3 = D
    parts = [
        _two_pin("R1", "R_0603", 3.0, 3.0, 0, (0, 1)),
        _two_pin("R2", "R_0603", 36.0, 26.0, 0, (1, 2)),
        _two_pin("R3", "R_0603", 36.0, 4.0, 90, (2, 3)),
        _two_pin("C1", "C_0603", 4.0, 26.0, 0, (3, 0)),
        _two_pin("U1", "SOT-23", 20.0, 15.0, 0, (0, 2), court=(-2.0, -1.7, 2.0, 1.7)),
        _two_pin("Q1", "SOT-23", 22.0, 16.0, 0, (1, 3), court=(-2.0, -1.7, 2.0, 1.7)),
    ]
    return Board(path=Path("synthetic.kicad_pcb"), parts=parts, nets=["A", "B", "C", "D"],
                 outline=(0.0, 0.0, 40.0, 30.0), outline_rectangular=True, load_route="synthetic")


@pytest.fixture(scope="session")
def kicad_cli() -> str:
    try:
        return find_kicad_cli()
    except KicadCliError as e:
        pytest.skip(f"kicad-cli not available: {e}")


@pytest.fixture(scope="session")
def repo_board() -> Path:
    return ROOT / "board.kicad_pcb"
