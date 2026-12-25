"""Route a placed board with Freerouting, then repair what it left, keeping only DRC-proven fixes.

    python3 -m pcb_place.autoroute placed.kicad_pcb --out run_dir --freerouting "<command>"

The input file is never modified. The result is <out>/routed.kicad_pcb.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import kicad
from .board import copper_text_boxes
from .sexpr import parse

BRIDGE = Path(__file__).with_name("kicad_bridge.py")
RULE_SUFFIXES = (".kicad_pro", ".kicad_dru")
DEFAULT_PYTHONS = [
    "/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3",
    "~/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3",
    r"C:\Program Files\KiCad\bin\python.exe",
    "/usr/bin/python3",
]


class RouteError(RuntimeError):
    pass


def find_kicad_python(configured: str | None = None) -> str:
    for cand in (configured, os.environ.get("KICAD_PYTHON"), *DEFAULT_PYTHONS):
        if cand and Path(cand).expanduser().is_file():
            return str(Path(cand).expanduser())
    raise RouteError("KiCad's Python not found; pass --kicad-python or set $KICAD_PYTHON")


def bridge(python: str, work: Path, request: dict):
    req = work / "request.json"
    req.write_text(json.dumps(request), encoding="utf-8")
    proc = subprocess.run([python, str(BRIDGE), str(req)], capture_output=True, text=True)
    for line in proc.stdout.splitlines():
        if line.startswith("BRIDGE "):
            answer = json.loads(line[len("BRIDGE "):])
            if answer["ok"]:
                return answer["result"]
            raise RouteError(f"KiCad reported failure for {request['op']}")
    raise RouteError(f"{request['op']} failed: {(proc.stderr or proc.stdout)[-2000:]}")


def copy_rules(source: Path, target: Path) -> None:
    for suffix in RULE_SUFFIXES:
        rules = source.with_suffix(suffix)
        if rules.exists():
            shutil.copy(rules, target.with_suffix(suffix))


MINIMUMS = {"track_width": "min_track_width", "clearance": "min_clearance",
            "via_diameter": "min_via_diameter", "via_drill": "min_through_hole_diameter"}


def board_rules(board: Path) -> dict:
    pro = board.with_suffix(".kicad_pro")
    if not pro.exists():
        return {}
    return json.loads(pro.read_text(encoding="utf-8")).get("board", {}).get("design_settings", {}).get("rules", {})


def raise_netclasses(board: Path) -> list[str]:
    """Lift net class sizes up to the board minimums, so the router cannot go below them."""
    pro = board.with_suffix(".kicad_pro")
    rules = board_rules(board)
    if not rules:
        return []
    data = json.loads(pro.read_text(encoding="utf-8"))
    raised = []
    for cls in data.get("net_settings", {}).get("classes", []):
        for key, minimum in MINIMUMS.items():
            if key in cls and cls[key] < rules.get(minimum, 0):
                raised.append(f"{cls.get('name')}.{key} {cls[key]} -> {rules[minimum]}")
                cls[key] = rules[minimum]
        ring = rules.get("min_via_annular_width", 0)
        if "via_diameter" in cls and "via_drill" in cls and cls["via_diameter"] < cls["via_drill"] + 2 * ring:
            cls["via_diameter"] = round(cls["via_drill"] + 2 * ring, 4)
            raised.append(f"{cls.get('name')}.via_diameter for the annular ring")
    if raised:
        pro.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return raised


def open_layers(board: Path) -> int:
    """On a two-layer board, let both layers be routed even if one is typed as a power plane."""
    text = board.read_text(encoding="utf-8")
    copper = re.findall(r'\(\d+ "[^"]+\.Cu" (?:signal|power|mixed|jumper)', text)
    if len(copper) != 2:
        return 0  # on boards with inner layers the planes are meant to stay whole
    text, n = re.subn(r'(\(\d+ "[^"]+\.Cu") (?:power|jumper)', r"\1 signal", text)
    if n:
        board.write_text(text, encoding="utf-8")
    return n


def _without_lists(text: str, head: str) -> tuple[str, int]:
    """Remove every parenthesised list starting with head, matching brackets."""
    count = 0
    while (start := text.find(head)) >= 0:
        depth, end = 0, start
        for end in range(start, len(text)):
            depth += {"(": 1, ")": -1}.get(text[end], 0)
            if depth == 0:
                break
        text = text[:start].rstrip(" ") + text[end + 1:].lstrip("\n")
        count += 1
    return text, count


def adjust_dsn(dsn: Path, board: Path) -> list[str]:
    """Fix two things the DSN export gets wrong for routing; return what was changed.

    On two-layer boards a plane lets the router assume its pads are already joined,
    but its own tracks then cut the copper pour apart, so ground is routed as tracks.
    Text printed in copper is not exported at all, so it is added as keepouts.
    """
    text = dsn.read_text(encoding="utf-8", errors="surrogateescape")
    root = parse(board.read_text(encoding="utf-8"))
    layers = root.child("layers")
    copper = [n.atoms() for n in (layers.children() if layers is not None else [])
              if n.atoms() and str(n.atoms()[0]).endswith(".Cu")]
    notes = []
    if len(copper) == 2:
        text, planes = _without_lists(text, "(plane ")
        if planes:
            notes.append(f"ground/power pours ignored while routing ({planes}), so those nets get real tracks")
    keepouts = []
    for atoms in copper:  # name, type, optional user name (which is what the DSN uses)
        name = str(atoms[2]) if len(atoms) > 2 else str(atoms[0])
        name = f'"{name}"' if " " in name else name  # Freerouting drops needlessly quoted layers
        for x0, y0, x1, y1 in copper_text_boxes(root, str(atoms[0])):
            corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
            points = "  ".join(f"{x * 1000:.0f} {-y * 1000:.0f}" for x, y in corners)
            keepouts.append(f'    (keepout "" (polygon {name} 0  {points}))\n')
    if keepouts:
        # A keepout naming a layer that is not defined yet is dropped, so they go after the layers.
        marker = text.index("(boundary", text.index("(structure"))
        text = text[:marker] + "".join(keepouts).lstrip() + "    " + text[marker:]
        notes.append(f"{len(keepouts)} copper text area(s) kept free of tracks")
    dsn.write_text(text, encoding="utf-8", errors="surrogateescape")
    return notes


def route(python: str, freerouting: str, board: Path, out: Path, timeout: int) -> Path:
    dsn, ses, routed = out / "board.dsn", out / "board.ses", out / "routed.kicad_pcb"
    for stale in (dsn, ses, routed):
        stale.unlink(missing_ok=True)
    bridge(python, out, {"op": "export_dsn", "board": str(board), "dsn": str(dsn)})
    for note in adjust_dsn(dsn, board):
        print(note)
    cmd = [*shlex.split(freerouting), "-de", str(dsn), "-do", str(ses), "--gui.enabled=false"]
    narrowest = board_rules(board).get("min_track_width", 0)
    if narrowest:  # Freerouting may neck tracks down at tight pads; stop at the board minimum
        cmd.append(f"--router.neck_width_um={math.ceil(round(narrowest * 1000, 3))}")
    with open(out / "freerouting.log", "w", encoding="utf-8") as log:
        subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, timeout=timeout, check=False)
    if not ses.exists():
        raise RouteError(f"Freerouting wrote no session file; see {out / 'freerouting.log'}")
    bridge(python, out, {"op": "import_ses", "board": str(board), "ses": str(ses), "out": str(routed)})
    copy_rules(board, routed)
    return routed


def _is_teardrop(node) -> bool:
    """A copper zone KiCad generated around an old track end; left behind it is an unreachable island."""
    attr = node.child("attr") if node.name == "zone" else None
    return attr is not None and attr.child("teardrop") is not None


def strip_tracks(board: Path) -> int:
    """Remove unlocked tracks, arcs, vias and the teardrops on them from a working copy; return how many."""
    text = board.read_text(encoding="utf-8")
    spans = sorted((n.start, n.end) for n in parse(text).children()
                   if (n.name in ("segment", "arc", "via") and "(locked yes)" not in text[n.start:n.end])
                   or _is_teardrop(n))
    pieces, pos = [], 0
    for start, end in spans:
        pieces.append(text[pos:start])
        pos = end
    board.write_text("".join(pieces) + text[pos:], encoding="utf-8")
    return len(spans)


def check(cli: str, board: Path) -> tuple[kicad.DrcResult, dict]:
    report = board.with_suffix(".drc.json")
    report.unlink(missing_ok=True)
    result = kicad.run_drc(cli, board, report)
    return result, json.loads(report.read_text(encoding="utf-8"))


def problems(report: dict) -> list[tuple[str, list[str]]]:
    """Unconnected items and starved thermals as (type, uuids)."""
    found = list(report.get("unconnected_items", []))
    found += [v for v in report.get("violations", [])
              if v.get("severity") == "error" and v["type"] == "starved_thermal"]
    return [(v["type"], sorted(i["uuid"] for i in v["items"])) for v in found]


def better(before: kicad.DrcResult, after: kicad.DrcResult) -> bool:
    """Fewer errors plus unconnected items, and nothing at all got worse."""
    if after.unconnected_count > before.unconnected_count or after.warning_count > before.warning_count:
        return False
    if any(n > before.errors_by_type.get(t, 0) for t, n in after.errors_by_type.items()):
        return False
    return after.error_count + after.unconnected_count < before.error_count + before.unconnected_count


def candidates(items: list[dict]) -> list[list[dict]]:
    """Small copper additions that might repair one problem, cheapest first."""
    out: list[list[dict]] = []

    def width(it):
        return min(it["track"], it.get("narrow", it["track"]))

    def track(it, a, b, layer):
        return {"type": "track", "net": it["net"], "start": list(a), "end": list(b),
                "width": width(it), "layer": layer}

    def shared(a, b):
        return [ly for ly in a if ly in b]

    def paths(it, a, b, layer):
        dx, dy = b[0] - a[0], b[1] - a[1]
        diag = min(abs(dx), abs(dy))
        sx, sy = math.copysign(diag, dx), math.copysign(diag, dy)
        out.append([track(it, a, b, layer)])
        for mid in ((a[0] + sx, a[1] + sy), (b[0] - sx, b[1] - sy)):
            if mid not in (a, b):
                out.append([track(it, a, mid, layer), track(it, mid, b, layer)])

    points = [(it, (it["x"], it["y"])) for it in items]
    if len(points) == 2:
        (a, pa), (b, pb) = points
        for layer in shared(a["layers"], b["layers"]):
            paths(a, pa, pb, layer)
    for it, pos in points:
        for n in it.get("neighbours", []):
            for layer in shared(it["layers"], n["layers"]):
                paths(it, pos, (n["x"], n["y"]), layer)
    for length in (1.2, 1.8, 2.6):
        for it, pos in points:
            for angle in (90, 270, 0, 180, 45, 135, 225, 315):
                end = (round(pos[0] + length * math.cos(math.radians(angle)), 4),
                       round(pos[1] + length * math.sin(math.radians(angle)), 4))
                via = {"type": "via", "net": it["net"], "at": list(end), "size": it["via"], "drill": it["drill"]}
                for layer in it["layers"]:
                    out.append([track(it, pos, end, layer), via])
                    out.append([track(it, pos, end, layer)])
    return out


def repair(python: str, cli: str, routed: Path, out: Path, max_tries: int,
           deadline: float = math.inf) -> tuple[list, list]:
    trial = out / "trial.kicad_pcb"
    result, report = check(cli, routed)
    fixed, given_up = [], []
    while True:
        todo = [p for p in problems(report) if p not in given_up]
        if not todo or time.monotonic() > deadline:
            return fixed, problems(report)
        kind, uuids = todo[0]
        info = bridge(python, out, {"op": "describe", "board": str(routed), "uuids": uuids})
        items = [info[u] for u in uuids if u in info]
        for tries, additions in enumerate(candidates(items)[:max_tries], 1):
            bridge(python, out, {"op": "apply", "board": str(routed), "out": str(trial), "additions": additions})
            copy_rules(routed, trial)
            new_result, new_report = check(cli, trial)
            if better(result, new_result):
                shutil.copy(trial, routed)
                result, report = new_result, new_report
                fixed.append({"type": kind, "tries": tries, "added": additions})
                print(f"  fixed {kind} after {tries} tries")
                break
        else:
            given_up.append((kind, uuids))
            print(f"  could not fix {kind}")


def not_worse(before: kicad.DrcResult, after: kicad.DrcResult) -> bool:
    return (after.unconnected_count <= before.unconnected_count and after.warning_count <= before.warning_count
            and all(n <= before.errors_by_type.get(t, 0) for t, n in after.errors_by_type.items()))


def escapes(pad: dict) -> list[list[dict]]:
    """Locked stub-and-via additions for one pad: shortest first, then away from its footprint's centre."""
    def key(additions):
        track, via = additions
        return (round(math.dist(track["start"], via["at"]), 2),
                -math.dist(via["at"], pad.get("centre", track["start"])))

    with_via = [c for c in candidates([{**pad, "neighbours": []}]) if len(c) == 2 and c[1]["type"] == "via"]
    return [[{**a, "lock": True} for a in c] for c in sorted(with_via, key=key)]


def preconnect(python: str, cli: str, start: Path, routed: Path, left: list, work: Path,
               max_tries: int) -> tuple[Path, int]:
    """Give each pad that could not be repaired its own via on the unrouted board.

    The additions are locked, so the autorouter has to go around them.
    """
    work.mkdir(exist_ok=True)
    pre, trial = work / "pre.kicad_pcb", work / "trial.kicad_pcb"
    shutil.copy(start, pre)
    copy_rules(start, pre)
    stuck = sorted({u for kind, uuids in left if kind == "unconnected_items" for u in uuids})
    info = bridge(python, work, {"op": "describe", "board": str(routed), "uuids": stuck}) if stuck else {}
    result, _ = check(cli, pre)
    added, tried = 0, []
    for uuid, item in info.items():
        if item["kind"] != "pad":
            continue
        for additions in escapes(item)[:max_tries]:
            bridge(python, work, {"op": "apply", "board": str(pre), "out": str(trial), "additions": additions})
            copy_rules(start, trial)
            new_result, _ = check(cli, trial)
            tried.append({"pad": uuid, "via_at": additions[1]["at"], "unconnected": new_result.unconnected_count,
                          "warnings": new_result.warning_count, "errors_by_type": new_result.errors_by_type})
            if not_worse(result, new_result):
                shutil.copy(trial, pre)
                result, added = new_result, added + 1
                break
    log = {"baseline": result.to_dict(), "tried": tried}
    (work / "preconnect.json").write_text(json.dumps(log, indent=2), encoding="utf-8")
    print(f"connect-first: {len(stuck)} stuck item(s), {len(tried)} position(s) tried, {added} pad(s) connected")
    return pre, added


def retry_stuck(python: str, cli: str, freerouting: str, start: Path, routed: Path, left: list,
                out: Path, timeout: int, max_tries: int, deadline: float = math.inf) -> list:
    """Route once more with the stuck pads connected first; keep that board only if it is better."""
    work = out / "retry"
    pre, added = preconnect(python, cli, start, routed, left, work, max_tries)
    if not added:
        return []
    print(f"routing again with {added} pad(s) connected first...")
    second = route(python, freerouting, pre, work, timeout)
    fixed, _ = repair(python, cli, second, work, max_tries, deadline)
    old, _ = check(cli, routed)
    new, _ = check(cli, second)
    total = lambda r: r.error_count + r.unconnected_count
    if total(new) < total(old) and all(n <= old.errors_by_type.get(t, 0) for t, n in new.errors_by_type.items()):
        shutil.copy(second, routed)
        print("  kept the second routing")
        return fixed
    print("  second routing was no better, kept the first")
    return []


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m pcb_place.autoroute", description=__doc__.splitlines()[0])
    ap.add_argument("board", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--freerouting", required=True, help='command, e.g. "java -jar freerouting.jar"')
    ap.add_argument("--keep-tracks", action="store_true", help="route around the input's existing tracks")
    ap.add_argument("--kicad-python")
    ap.add_argument("--kicad-cli")
    ap.add_argument("--timeout", type=int, default=900, help="seconds allowed for Freerouting")
    ap.add_argument("--max-tries", type=int, default=60, help="candidates per problem")
    ap.add_argument("--repair-seconds", type=int, help="stop trying repairs after this long")
    args = ap.parse_args(argv)

    board, out = args.board.resolve(), args.out.resolve()
    if board.parent == out and board.name in ("routed.kicad_pcb", "trial.kicad_pcb", "input.kicad_pcb"):
        raise RouteError("choose an --out folder that does not hold the input board")
    out.mkdir(parents=True, exist_ok=True)
    python = find_kicad_python(args.kicad_python)
    cli = kicad.find_kicad_cli(args.kicad_cli)

    start = out / "input.kicad_pcb"
    shutil.copy(board, start)
    copy_rules(board, start)
    if not args.keep_tracks:
        removed = strip_tracks(start)
        if removed:
            print(f"removed {removed} existing tracks and vias from the working copy before routing")
    for change in raise_netclasses(start):
        print(f"net class below the board minimum, raised: {change}")
    if open_layers(start):
        print("a layer was marked as a power plane; routing on both layers")
    before, _ = check(cli, start)

    print("routing...")
    routed = route(python, args.freerouting, start, out, args.timeout)
    print("repairing...")
    deadline = time.monotonic() + args.repair_seconds if args.repair_seconds else math.inf
    fixed, left = repair(python, cli, routed, out, args.max_tries, deadline)
    if left and time.monotonic() < deadline:
        fixed += retry_stuck(python, cli, args.freerouting, start, routed, left, out,
                             args.timeout, args.max_tries, deadline)
    after, report = check(cli, routed)
    left = problems(report)

    vanished = {t: n - after.errors_by_type.get(t, 0) for t, n in before.errors_by_type.items()
                if t != "starved_thermal" and after.errors_by_type.get(t, 0) < n}
    summary = {
        "routed_board": str(routed),
        "fixes_applied": len(fixed),
        "unconnected": after.unconnected_count,
        "errors_by_type": after.errors_by_type,
        "errors_before_routing": before.errors_by_type,
        "not_fixed": [kind for kind, _ in left],
        "errors_that_vanished_in_routing": vanished,
    }
    (out / "autoroute.json").write_text(json.dumps({**summary, "fixes": fixed}, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    if vanished:
        print("WARNING: errors present before routing are gone; check by hand that nothing was lost.")
    return 0 if not after.error_count and not after.unconnected_count else 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RouteError, kicad.KicadCliError, subprocess.TimeoutExpired) as e:
        sys.exit(f"error: {e}")
