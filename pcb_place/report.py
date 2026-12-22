"""out/report.json and out/report.md. No timestamps, so equal seeds give equal files."""
from __future__ import annotations

import json
import math
from pathlib import Path

from .anneal import AnnealResult
from .board import Board
from .verify import Verification
from .writer import WriteInfo


def moved_parts(board: Board, result: AnnealResult) -> list[dict]:
    rows = []
    for i, p in enumerate(board.parts):
        nx, ny, nr = float(result.best.x[i]), float(result.best.y[i]), float(result.best.rot[i])
        d = math.hypot(nx - p.x, ny - p.y)
        rows.append({
            "ref": p.ref, "from": [round(p.x, 4), round(p.y, 4)], "to": [round(nx, 4), round(ny, 4)],
            "distance_mm": round(d, 3), "rotation_from": round(p.rot % 360, 3), "rotation_to": round(nr % 360, 3),
        })
    return sorted(rows, key=lambda r: (-r["distance_mm"], r["ref"]))


def build(board: Board, config: dict, result: AnnealResult, written: WriteInfo,
          check: Verification) -> dict:
    threshold = float(config.get("report", {}).get("moved_threshold_mm", 10.0))
    moves = moved_parts(board, result)
    return {
        "hpwl_before_mm": round(result.initial_terms.hpwl, 4),
        "hpwl_after_mm": round(result.best_terms.hpwl, 4),
        "moves_accepted": result.accepted,
        "drc_errors_before": check.drc_before.error_count,
        "drc_errors_after": check.drc_after.error_count,
        "seed": config["seed"],
        "candidate_accepted": check.accepted,
        "candidate_reason": check.reason,
        "load_route": board.load_route,
        "board": board.path.name,
        "candidate": written.path.name,
        "outline_bbox_mm": [round(v, 4) for v in board.outline],
        "outline_rectangular": board.outline_rectangular,
        "objective_before": result.initial_terms.to_dict(),
        "objective_after": result.best_terms.to_dict(),
        "anneal": {
            "iterations": result.iterations,
            "stop_reason": result.stop_reason,
            "accepted_by_move": result.accepted_by_move,
            "t_start": round(result.t_start, 6),
            "t_end": round(result.t_end, 6),
        },
        "drc": {
            "before": {k: v for k, v in check.drc_before.to_dict().items() if k != "report"},
            "after": {k: v for k, v in check.drc_after.to_dict().items() if k != "report"},
            "added_errors_by_type": check.added_errors,
            "api_second_signal": check.api_drc,
        },
        "reload_check": check.reload_check,
        "routing": {
            "tracks_and_vias_removed": written.removed_items,
            "nets_cleared": written.cleared_nets,
        },
        "fixed_parts": {p.ref: p.fixed_reason for p in board.parts if p.fixed},
        "moved_threshold_mm": threshold,
        "parts_moved_over_threshold": [m for m in moves if m["distance_mm"] > threshold],
        "all_parts": moves,
        "warnings": board.warnings,
    }


def write(out_dir: Path, rep: dict) -> tuple[Path, Path]:
    jpath, mpath = out_dir / "report.json", out_dir / "report.md"
    jpath.write_text(json.dumps(rep, indent=2) + "\n")
    mpath.write_text(markdown(rep))
    return jpath, mpath


def markdown(r: dict) -> str:
    status = "accepted" if r["candidate_accepted"] else "**rejected**"
    hb, ha = r["hpwl_before_mm"], r["hpwl_after_mm"]
    pct = (1 - ha / hb) * 100 if hb else 0.0
    lines = [
        f"# Placement report: {r['board']}",
        "",
        f"Candidate `{r['candidate']}` {status}: {r['candidate_reason']}.",
        "",
        "| | Before | After |",
        "|---|---:|---:|",
        f"| HPWL (mm) | {hb:.3f} | {ha:.3f} ({pct:.1f}% lower) |",
        f"| DRC errors | {r['drc_errors_before']} | {r['drc_errors_after']} |",
        f"| DRC warnings | {r['drc']['before']['warning_count']} | {r['drc']['after']['warning_count']} |",
        f"| DRC unconnected items | {r['drc']['before']['unconnected_count']} | {r['drc']['after']['unconnected_count']} |",
        f"| Objective | {r['objective_before']['total']:.3f} | {r['objective_after']['total']:.3f} |",
        "",
        f"- Seed: {r['seed']}",
        f"- Moves accepted: {r['moves_accepted']} of {r['anneal']['iterations']} iterations "
        f"({r['anneal']['stop_reason']})",
        f"- Load route: {r['load_route']}",
        f"- Tracks/vias removed on moved nets: {r['routing']['tracks_and_vias_removed']}"
        + (f" ({', '.join(r['routing']['nets_cleared'])})" if r['routing']['nets_cleared'] else ""),
        "",
        f"## Parts moved more than {r['moved_threshold_mm']:g} mm",
        "",
    ]
    moved = r["parts_moved_over_threshold"]
    if moved:
        lines += ["| Part | From (mm) | To (mm) | Distance (mm) | Rotation |", "|---|---|---|---:|---|"]
        for m in moved:
            lines.append(f"| {m['ref']} | {m['from'][0]:g}, {m['from'][1]:g} | {m['to'][0]:g}, {m['to'][1]:g} "
                         f"| {m['distance_mm']:.2f} | {m['rotation_from']:g}° → {m['rotation_to']:g}° |")
    else:
        lines.append("None.")
    if r["warnings"]:
        lines += ["", "## Warnings", ""] + [f"- {w}" for w in r["warnings"]]
    return "\n".join(lines) + "\n"
