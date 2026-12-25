"""pcb-place stage 1: load a KiCad board, anneal the placement, check DRC, report."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pcb_place import kicad, report
from pcb_place.anneal import anneal
from pcb_place.board import BoardError, load_board
from pcb_place.kicad import KicadCliError
from pcb_place.verify import verify
from pcb_place.writer import write_candidate


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--board", required=True, type=Path)
    ap.add_argument("--config", required=True, type=Path)
    ap.add_argument("--out", default=Path("out"), type=Path)
    args = ap.parse_args(argv)

    config = json.loads(args.config.read_text())
    out_dir: Path = args.out
    if out_dir.resolve() == args.board.resolve().parent:
        print("error: --out must not be the board's own folder (the original must stay untouched)",
              file=sys.stderr)
        return 2
    out_dir.mkdir(parents=True, exist_ok=True)
    log_file = (out_dir / "anneal.log").open("w")

    def log(msg: str) -> None:
        print(msg)
        log_file.write(msg + "\n")

    try:
        board = load_board(args.board, config)
        cli = kicad.find_kicad_cli(config.get("kicad_cli"))
    except (BoardError, KicadCliError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    log(f"load route: {board.load_route}")
    log(f"outline bbox: {board.outline} rectangular={board.outline_rectangular}")
    log(f"{len(board.parts)} parts, {len(board.nets)} nets")
    for w in board.warnings:
        log(f"warning: {w}")

    result = anneal(board, config, log=log)
    candidate = out_dir / "board_candidate.kicad_pcb"
    written = write_candidate(args.board, candidate, board, result.best, config)
    log(f"wrote {candidate}: {len(written.moved)} parts moved, {written.removed_items} tracks/vias removed "
        f"on {len(written.cleared_nets)} nets")

    check = verify(cli, args.board, candidate, out_dir, board, result.best, ignore=tuple(config.get("ignore_drc_types", ())))
    log(f"DRC errors {check.drc_before.error_count} -> {check.drc_after.error_count}; "
        f"unconnected {check.drc_before.unconnected_count} -> {check.drc_after.unconnected_count}")
    log(f"reload check: {check.reload_check}")
    log(f"API DRC: {check.api_drc}")
    log(f"candidate {'ACCEPTED' if check.accepted else 'REJECTED'}: {check.reason}")

    rep = report.build(board, config, result, written, check)
    jpath, mpath = report.write(out_dir, rep)
    log(f"wrote {jpath} and {mpath}")
    log_file.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
