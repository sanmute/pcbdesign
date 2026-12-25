"""Run the whole pipeline on several boards and tabulate what worked and what did not.

    python3 bench.py --out ~/Downloads/bench --freerouting "<command>" board1.kicad_pcb board2.kicad_pcb

Each board is copied first; the originals are never modified. For each one the
original placement and pcb-place's placement are routed with the same autorouter.
With --runs above 1 the table shows the middle value and the range. Finished
boards and routing runs are skipped on a rerun; use a new --out folder after
changing the tool.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

from pcb_place.sexpr import fnum, parse

REPO = Path(__file__).resolve().parent
GROUND = re.compile(r"GND|VSS", re.IGNORECASE)
FIXED_REF = re.compile(r"^(J|P|CN|CON|SW|S|BTN|H|MH|RV|RE|ENC|LED|BT|TP|FID|DS|LCD)\d+$")
FIXED_FOOTPRINT = re.compile(
    r"connector|mountinghole|usb|jack|switch|button|potentiometer|encoder|led|display|fiducial|testpoint|logo|antenna",
    re.IGNORECASE)


def footprints(board: Path) -> dict[str, dict]:
    """Reference -> footprint name, keepout ownership and netted pad positions."""
    out = {}
    for fp in [*parse(board.read_text(encoding="utf-8")).children()]:
        if fp.name not in ("footprint", "module"):
            continue
        ref = None
        for p in fp.children("property"):
            if str(p.atoms()[0]) == "Reference":
                ref = str(p.atoms()[1])
        for t in fp.children("fp_text"):
            if str(t.atoms()[0]) == "reference":
                ref = str(t.atoms()[1])
        at = fp.child("at").atoms()
        x, y = fnum(at[0]), fnum(at[1])
        rot = math.radians(fnum(at[2]) if len(at) > 2 and at[2] not in ("locked", "unlocked") else 0.0)
        pads = []
        for pad in fp.children("pad"):
            pa, net = pad.child("at").atoms(), pad.child("net")
            px, py = fnum(pa[0]), fnum(pa[1])
            if net is not None and net.atoms():
                pads.append((str(net.atoms()[-1]), x + px * math.cos(rot) + py * math.sin(rot),
                             y - px * math.sin(rot) + py * math.cos(rot)))
        if ref:
            out[ref] = {"name": str(fp.atoms()[0]) if fp.atoms() else "",
                        "keepout": any(z.child("keepout") is not None for z in fp.children("zone")),
                        "pads": pads}
    return out


def fixed_parts(parts: dict) -> list[str]:
    """Parts a user would normally place by hand: panel parts, holes, and owners of keepouts."""
    return sorted(ref for ref, p in parts.items()
                  if FIXED_REF.match(ref) or FIXED_FOOTPRINT.search(p["name"]) or p["keepout"])


def proximity_pairs(parts: dict, max_mm: float = 5.0, original_within: float = 10.0) -> list[dict]:
    """Guess decoupling pairs: a capacitor to ground and the chip it sits next to on the original."""
    pairs = []
    for ref, part in sorted(parts.items()):
        nets = {n for n, _, _ in part["pads"]}
        power = [n for n in nets if not GROUND.search(n)]
        if not re.match(r"^C\d+$", ref) or len(nets) != 2 or len(power) != 1:
            continue
        near = [(math.hypot(x - x2, y - y2), chip)
                for chip, other in parts.items() if re.match(r"^(U|IC)\d+$", chip)
                for n, x, y in part["pads"] if n == power[0]
                for n2, x2, y2 in other["pads"] if n2 == n]
        if near and min(near)[0] <= original_within:
            pairs.append({"part": ref, "to": min(near)[1], "max_mm": max_mm})
    return pairs


def make_config(board: Path, seed: int) -> dict:
    config = json.loads((REPO / "config.json").read_text(encoding="utf-8"))
    parts = footprints(board)
    config.update(seed=seed, hot_parts=[], courtyard_spacing_mm=0.25,
                  fixed_parts=fixed_parts(parts), proximity=proximity_pairs(parts))
    config["weights"]["proximity"] = 20.0
    config["anneal"].update(max_iterations=1_000_000, stall_iterations=1_000_000)
    config["routing"]["remove_all_tracks"] = True
    config["anneal"]["t_end"] = 0.05
    config["through_hole_blocks_both_sides"] = True
    config["no_new_overlap"] = True
    config["weights"].update(overlap=0.0, outside=0.0)  # limits above replace these rewards
    config["anneal"]["t_start"] = 5.0  # refine the existing layout instead of scattering it
    config["ignore_drc_types"] = ["silk_overlap", "silk_over_copper", "silk_edge_clearance", "starved_thermal"]
    return config


def measure(routed: Path) -> dict:
    """Track length and via count of a routed board."""
    length, vias = 0.0, 0
    for n in parse(routed.read_text(encoding="utf-8")).children():
        if n.name == "via":
            vias += 1
        elif n.name in ("segment", "arc"):
            pts = [n.child(k) for k in ("start", "mid", "end")]
            xy = [(fnum(p.atoms()[0]), fnum(p.atoms()[1])) for p in pts if p is not None]
            length += sum(math.dist(a, b) for a, b in zip(xy, xy[1:]))
    return {"track_mm": round(length, 1), "vias": vias}


def run(cmd: list, log: Path, timeout: int) -> tuple[int, str]:
    with open(log, "w", encoding="utf-8") as f:
        try:
            code = subprocess.run([str(c) for c in cmd], cwd=REPO, stdout=f, stderr=subprocess.STDOUT,
                                  timeout=timeout, check=False).returncode
        except subprocess.TimeoutExpired:
            f.write(f"\nTIMEOUT after {timeout} s\n")
            code = -1
    return code, log.read_text(encoding="utf-8", errors="replace")


def route(board: Path, out: Path, args) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    started = time.time()
    code, text = run([sys.executable, "-u", "-m", "pcb_place.autoroute", board, "--out", out,
                      "--freerouting", args.freerouting, "--max-tries", 20, "--timeout", args.timeout,
                      "--repair-seconds", args.repair_seconds],
                     out / "log.txt", 3 * args.timeout + args.repair_seconds)
    summary = out / "autoroute.json"
    if code not in (0, 2) or not summary.exists():
        lines = text.strip().splitlines() or ["no output"]
        reason = next((ln for ln in reversed(lines) if ln.startswith(("error:", "TIMEOUT"))), lines[-1])
        return {"failed": "Freerouting ran out of time" if "timed out" in reason else reason[:160]}
    data = json.loads(summary.read_text(encoding="utf-8"))
    before = dict(data.get("errors_before_routing", {}))
    before.pop("starved_thermal", None)  # ignored at placement, so it must still count after routing
    added = {t: n - before.get(t, 0) for t, n in data["errors_by_type"].items() if n > before.get(t, 0)}
    return {"unconnected": data["unconnected"], "errors": added,
            "seconds": round(time.time() - started), **measure(out / "routed.kicad_pcb")}


def route_runs(board: Path, out: Path, args) -> dict:
    """Route the same placement args.runs times, keeping every result."""
    runs = []
    for k in range(1, args.runs + 1):
        folder = out / f"run{k}"
        done = folder / "result.json"
        if done.exists():
            runs.append(json.loads(done.read_text(encoding="utf-8")))
            continue
        print(f"  {out.name} {k}/{args.runs}", flush=True)
        shutil.rmtree(folder, ignore_errors=True)
        runs.append(route(board, folder, args))
        done.write_text(json.dumps(runs[-1], indent=2), encoding="utf-8")
    return {"runs": runs}


def copy_board(source: Path, work: Path) -> Path:
    """A working copy with its project and rule files."""
    work.mkdir(parents=True, exist_ok=True)
    board = work / "original.kicad_pcb"
    shutil.copy(source, board)
    for suffix in (".kicad_pro", ".kicad_dru"):
        if source.with_suffix(suffix).exists():
            shutil.copy(source.with_suffix(suffix), board.with_suffix(suffix))
    return board


def place(board: Path, config: dict, work: Path, args) -> dict:
    """Place with config's seed: the verdict, how many parts moved, and the candidate if accepted."""
    work.mkdir(parents=True, exist_ok=True)
    (work / "config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    out = work / "place"
    shutil.rmtree(out, ignore_errors=True)
    code, text = run([sys.executable, "-u", "run_placement.py", "--board", board, "--config", work / "config.json",
                      "--out", out], work / "place.log", args.timeout)
    verdict = [ln for ln in text.splitlines() if ln.startswith(("candidate ACCEPTED", "candidate REJECTED"))]
    if code or not verdict:
        return {"crashed": (text.strip().splitlines() or ["no output"])[-1][:200]}
    moved = re.search(r"(\d+) parts moved", text)
    accepted = verdict[-1].startswith("candidate ACCEPTED")
    return {"verdict": verdict[-1].removeprefix("candidate "), "moved": int(moved.group(1)) if moved else None,
            "candidate": out / "board_candidate.kicad_pcb" if accepted else None}


def bench_board(source: Path, work: Path, args) -> dict:
    board = copy_board(source, work)
    result = {"board": source.stem, "placement": "not run"}
    try:
        config = make_config(board, args.seed)
    except Exception as e:  # noqa: BLE001  (a board we cannot read is a result, not a crash)
        result["placement"] = f"could not read board: {type(e).__name__}: {e}"
        return result
    result.update(parts=len(footprints(board)), fixed=len(config["fixed_parts"]), pairs=len(config["proximity"]))
    result["original"] = route_runs(board, work / "route_original", args)

    for seed in range(args.seed, args.seed + args.attempts):
        config["seed"] = seed
        placed = place(board, config, work, args)
        if "crashed" in placed:
            result["placement"] = "crashed: " + placed["crashed"]
            return result
        result["moved"] = placed["moved"]
        result["placement"] = f"seed {seed}, {placed['moved']} moved: {placed['verdict']}"
        if placed["candidate"]:
            result["placed"] = route_runs(placed["candidate"], work / "route_placed", args)
            return result
    return result


def spread(values: list[float], fmt: str = "{:g}") -> str:
    """Middle value, followed by the range when the runs differ."""
    low, mid, high = (fmt.format(v) for v in (min(values), statistics.median(values), max(values)))
    return mid if low == high else f"{mid} ({low} to {high})"


def cell(result: dict | None) -> str:
    if not result:
        return "-"
    ok = [r for r in result["runs"] if "failed" not in r]
    failed = [r["failed"] for r in result["runs"] if "failed" in r]
    if not ok:
        return "failed: " + failed[0]
    text = (f"{spread([r['unconnected'] for r in ok])} unconnected, "
            f"{spread([sum(r['errors'].values()) for r in ok])} new errors, "
            f"{spread([r['track_mm'] / 1000 for r in ok], '{:.2f}')} m, "
            f"{spread([r['vias'] for r in ok])} vias")
    return text + (f"; {len(failed)} run(s) failed" if failed else "")


def connected_lengths(result: dict | None) -> list[float]:
    """Track lengths of the fully connected runs, if they are most of the runs."""
    runs = (result or {}).get("runs", [])
    lengths = [r["track_mm"] for r in runs if r.get("unconnected") == 0]
    return lengths if 2 * len(lengths) > len(runs) else []


def change(r: dict) -> str:
    a, b = connected_lengths(r.get("original")), connected_lengths(r.get("placed"))
    if r.get("moved") == 0 or not a or not b:
        return "-"
    text = f"{100 * (statistics.median(b) / statistics.median(a) - 1):+.0f}%"
    return text + (" (within router noise)" if max(a) >= min(b) and max(b) >= min(a) else "")


def table(results: list[dict]) -> str:
    lines = ["| Board | Parts (fixed) | Placement | Original routed | pcb-place routed | Track change |",
             "|---|---|---|---|---|---|"]
    for r in results:
        lines.append(f"| {r['board']} | {r.get('parts', '-')} ({r.get('fixed', '-')}) | {r['placement']} | "
                     f"{cell(r.get('original'))} | {cell(r.get('placed'))} | {change(r)} |")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("boards", nargs="+", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--freerouting", required=True)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--attempts", type=int, default=3, help="placement seeds to try before giving up")
    ap.add_argument("--timeout", type=int, default=3600, help="seconds per stage")
    ap.add_argument("--repair-seconds", type=int, default=600)
    ap.add_argument("--runs", type=int, default=1, help="routing runs per placement")
    args = ap.parse_args(argv)
    args.out = args.out.expanduser().resolve()
    args.out.mkdir(parents=True, exist_ok=True)

    results = []
    for source in args.boards:
        source = source.expanduser().resolve()
        work = args.out / f"{source.parent.name}_{source.stem}".replace(" ", "_")
        done = work / "result.json"
        if done.exists():
            results.append(json.loads(done.read_text(encoding="utf-8")))
        else:
            print(f"{source.stem}: running...", flush=True)
            results.append(bench_board(source, work, args))
            done.write_text(json.dumps(results[-1], indent=2), encoding="utf-8")
        (args.out / "results.md").write_text(table(results), encoding="utf-8")
    print(table(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
