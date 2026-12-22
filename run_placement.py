"""pcb-place stage 1: load a KiCad board, anneal the placement, check DRC, report."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pcb_place.anneal import anneal
from pcb_place.board import BoardError, load_board
from pcb_place.kicad import KicadCliError


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--board", required=True, type=Path)
    ap.add_argument("--config", required=True, type=Path)
    ap.add_argument("--out", default=Path("out"), type=Path)
    args = ap.parse_args(argv)

    config = json.loads(args.config.read_text())
    try:
        board = load_board(args.board, config)
    except (BoardError, KicadCliError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    print(f"load route: {board.load_route}")
    print(f"outline bbox: {board.outline} rectangular={board.outline_rectangular}")
    print(f"{len(board.parts)} parts, {len(board.nets)} nets")
    for w in board.warnings:
        print(f"warning: {w}")

    result = anneal(board, config)
    print(f"HPWL {result.initial_terms.hpwl:.3f} -> {result.best_terms.hpwl:.3f} mm")
    return 0


if __name__ == "__main__":
    sys.exit(main())
