import argparse
import json
import sys
from pathlib import Path

import numpy as np


def main() -> None:
    parser = argparse.ArgumentParser(description="Scramble movable parts, anneal, and check the optimiser recovers the layout.")
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--board", required=True, type=Path)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--scramble-seed", type=int, default=1)
    parser.add_argument("--write-dir", type=Path, default=None)
    args = parser.parse_args()

    sys.path.insert(0, str(args.repo))
    from pcb_place.anneal import anneal
    from pcb_place.board import load_board
    from pcb_place import kicad
    from pcb_place.objective import Objective, State
    from pcb_place.verify import verify
    from pcb_place.writer import write_candidate

    config = json.loads(args.config.read_text(encoding="utf-8"))
    board = load_board(args.board, config)
    obj = Objective(board, config)

    original = State.from_board(board)
    original_terms = obj.full(original)

    rng = np.random.default_rng(args.scramble_seed)
    xmin, ymin, xmax, ymax = board.outline
    scrambled = original.copy()
    for i, part in enumerate(board.parts):
        if part.fixed:
            continue
        scrambled.x[i] = rng.uniform(xmin, xmax)
        scrambled.y[i] = rng.uniform(ymin, ymax)
        scrambled.rot[i] = rng.choice([0.0, 90.0, 180.0, 270.0])
    scrambled_terms = obj.full(scrambled)

    result = anneal(board, config, state=scrambled, log=lambda _: None)
    final = result.best_terms

    gap = scrambled_terms.hpwl - original_terms.hpwl
    recovered = (scrambled_terms.hpwl - final.hpwl) / gap if gap > 0 else None
    candidate_info = None
    if args.write_dir is not None:
        out_dir = args.write_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        candidate = out_dir / "board_candidate.kicad_pcb"
        written = write_candidate(args.board, candidate, board, result.best, config)
        cli = kicad.find_kicad_cli(config.get("kicad_cli"))
        check = verify(cli, args.board, candidate, out_dir, board, result.best)
        candidate_info = {
            "parts_moved": len(written.moved),
            "accepted": check.accepted,
            "reason": check.reason,
            "drc_errors_before": check.drc_before.error_count,
            "drc_errors_after": check.drc_after.error_count,
            "candidate_path": str(candidate),
        }
    out = {
        "original_hpwl_mm": round(original_terms.hpwl, 3),
        "scrambled_hpwl_mm": round(scrambled_terms.hpwl, 3),
        "annealed_hpwl_mm": round(final.hpwl, 3),
        "annealed_below_original": final.hpwl < original_terms.hpwl - 1e-6,
        "fraction_of_scramble_recovered": None if recovered is None else round(recovered, 4),
        "movable_parts": sum(1 for p in board.parts if not p.fixed),
        "iterations": result.iterations,
        "stop_reason": result.stop_reason,
        "candidate": candidate_info,
    }
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
