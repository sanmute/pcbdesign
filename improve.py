"""Try a few new placements of one board and keep one only if it routes better than the original.

    python3 improve.py board.kicad_pcb --out ~/Downloads/improve --freerouting "<command>"

The original placement and each new one are routed with the same autorouter. A new
placement wins only if it leaves no more links unconnected, adds no more errors of
any kind, and needs at least --min-gain percent less track. The result is written
to best.kicad_pcb: the winning routed board, or else your file exactly as it was.
The input file is never modified.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

import bench


def rejection(original: dict, candidate: dict, min_gain: float) -> str | None:
    """Why a routed candidate does not beat the routed original, or None if it does."""
    if "failed" in candidate:
        return "routing failed: " + candidate["failed"]
    if candidate["unconnected"] > original["unconnected"]:
        return f"{candidate['unconnected']} links unconnected, original {original['unconnected']}"
    worse = [t for t, n in candidate["errors"].items() if n > original["errors"].get(t, 0)]
    if worse:
        return "more errors: " + ", ".join(sorted(worse))
    gain = 100 * (1 - candidate["track_mm"] / original["track_mm"]) if original["track_mm"] else 0.0
    if gain < min_gain:
        return f"track {-gain:+.0f}%, needs to be at least {min_gain:g}% shorter"
    return None


def rank(result: dict) -> tuple:
    return result["unconnected"], sum(result["errors"].values()), result["track_mm"]


def describe(result: dict) -> str:
    return bench.cell({"runs": [result]})


def hand_over(chosen: Path, out: Path) -> Path:
    best = out / "best.kicad_pcb"
    shutil.copy(chosen, best)
    for suffix in (".kicad_pro", ".kicad_dru"):
        best.with_suffix(suffix).unlink(missing_ok=True)
        if chosen.with_suffix(suffix).exists():
            shutil.copy(chosen.with_suffix(suffix), best.with_suffix(suffix))
    return best


def improve(source: Path, out: Path, args) -> tuple[Path, list[str]]:
    board = bench.copy_board(source, out)
    config = bench.make_config(board, args.seed)
    print("routing your placement...", flush=True)
    original = bench.route_runs(board, out / "route_original", args)["runs"][0]
    if "failed" in original:
        return hand_over(source, out), [f"Kept your file: your placement could not be routed ({original['failed']})."]
    lines = [f"Your placement, autorouted: {describe(original)}"]
    winners = []
    for number, seed in enumerate(range(args.seed, args.seed + args.candidates), 1):
        print(f"placement {number} of {args.candidates}...", flush=True)
        work = out / f"candidate{number}"
        config["seed"] = seed
        placed = bench.place(board, config, work, args)
        name = f"Placement {number}"
        if "crashed" in placed:
            lines.append(f"{name}: placer crashed: {placed['crashed']}")
        elif not placed["candidate"]:
            lines.append(f"{name}: {placed['verdict']}")
        elif placed["moved"] == 0:
            lines.append(f"{name}: no parts moved")
        else:
            result = bench.route_runs(placed["candidate"], work / "route", args)["runs"][0]
            why = rejection(original, result, args.min_gain)
            lines.append(f"{name}: " + ("" if "failed" in result else describe(result) + " - ")
                         + (f"not used ({why})" if why else "beats your placement"))
            if not why:
                winners.append((rank(result), number, work / "route" / "run1" / "routed.kicad_pcb"))
    if not winners:
        lines.append("Kept your file: no new placement routed better.")
        return hand_over(source, out), lines
    _, number, routed = min(winners)
    lines.append(f"Chose placement {number}. It is autorouted and has not been checked for heat, noise or "
                 "signal quality; review it before using it. Silkscreen labels may need tidying.")
    return hand_over(routed, out), lines


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("board", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--freerouting", required=True)
    ap.add_argument("--candidates", type=int, default=3, help="new placements to try")
    ap.add_argument("--min-gain", type=float, default=5.0, help="percent less track a winner needs")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--timeout", type=int, default=3600, help="seconds per stage")
    ap.add_argument("--repair-seconds", type=int, default=600)
    args = ap.parse_args(argv)
    args.runs = 1
    source, args.out = args.board.expanduser().resolve(), args.out.expanduser().resolve()
    if not source.is_file():
        ap.error(f"no such board: {source}")
    if args.out == source.parent:
        ap.error("--out must be a different folder from the board's own")
    # Old routing results must not be mistaken for this run's.
    for old in (args.out / "route_original", *args.out.glob("candidate*")):
        shutil.rmtree(old, ignore_errors=True)
    best, lines = improve(source, args.out, args)
    report = "\n".join(lines) + f"\nResult: {best}\n"
    (args.out / "report.md").write_text(report.replace("\n", "\n\n"), encoding="utf-8")
    print("\n" + report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
