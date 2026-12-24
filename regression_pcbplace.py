import argparse
import csv
import re
import json
import sys
from pathlib import Path


PLACEHOLDER = re.compile(r"^M[0-9A-Z]{4}$")
MARKUP = re.compile(r"[{}~]")


def truth_pads(truth_dir: Path) -> list:
    out = []
    with open(truth_dir / "truth_pads.csv", newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["net"] in ("", "N/C"):
                continue
            out.append({"x": float(row["x_mm"]), "y": float(row["y_mm"]), "net": row["net"],
                        "ref": row["ref"], "pad": row["pad"]})
    return out


def placed_pads(board) -> list:
    from pcb_place.board import rotate

    out = []
    for part in board.parts:
        if not len(part.pad_net):
            continue
        glob = rotate(part.pad_local, part.rot) + [part.x, part.y]
        for (gx, gy), net_i, pin in zip(glob, part.pad_net, part.pad_pin):
            out.append({"x": float(gx), "y": float(gy), "net": board.nets[net_i], "ref": part.ref, "pad": pin})
    return out


def match_by_position(want: list, got: list, tol: float = 0.05) -> dict:
    matched = 0
    wrong = []
    case_only = []
    unconnected_ok = []
    markup_only = []
    missing = []
    used = set()
    for w in want:
        best = None
        best_d = tol
        for j, g in enumerate(got):
            if j in used:
                continue
            d = ((w["x"] - g["x"]) ** 2 + (w["y"] - g["y"]) ** 2) ** 0.5
            if d <= best_d:
                best, best_d = j, d
        if best is None:
            missing.append(w)
            continue
        used.add(best)
        g = got[best]
        if w["net"].startswith("unconnected-") and PLACEHOLDER.match(g["net"]):
            unconnected_ok.append(w)
            matched += 1
        elif g["net"] == w["net"]:
            matched += 1
        elif g["net"].upper() == w["net"].upper():
            case_only.append({"truth": w, "placed": g})
            matched += 1
        elif MARKUP.sub("", g["net"]).upper() == MARKUP.sub("", w["net"]).upper():
            markup_only.append({"truth": w, "placed": g})
            matched += 1
        else:
            wrong.append({"truth": w, "placed": g})
    return {
        "truth_pads": len(want),
        "placed_pads": len(got),
        "position_matches": matched + len(wrong),
        "net_match": matched,
        "net_mismatch": len(wrong),
        "net_case_only_difference": len(case_only),
        "unconnected_both_sides": len(unconnected_ok),
        "net_overbar_markup_difference": len(markup_only),
        "truth_without_placed_pad": len(missing),
        "placed_without_truth_pad": len(got) - len(used),
        "mismatch_examples": wrong[:10],
        "unmatched_truth_examples": missing[:10],
    }


def offset_diagnostic(want: list, got: list) -> dict:
    import statistics

    dxs, dys = [], []
    for w in want:
        best = min(got, key=lambda g: (w["x"] - g["x"]) ** 2 + (w["y"] - g["y"]) ** 2)
        dxs.append(w["x"] - best["x"])
        dys.append(w["y"] - best["y"])
    dx = statistics.median(dxs)
    dy = statistics.median(dys)
    shifted = [dict(g, x=g["x"] + dx, y=g["y"] + dy) for g in got]
    res = match_by_position(want, shifted)
    return {"median_offset_mm": [round(dx, 4), round(dy, 4)], "after_offset": {k: v for k, v in res.items() if "examples" not in k}}


def ipcd356_pads(repo: Path, board_path: Path, config: dict) -> list:
    sys.path.insert(0, str(repo))
    from pcb_place import kicad

    cli = kicad.find_kicad_cli(config.get("kicad_cli"))
    rows = kicad.export_ipcd356(cli, board_path)
    return [{"x": r.x, "y": r.y, "net": r.net, "ref": r.ref, "pad": r.pin} for r in rows if r.net not in ("N/C", "")]


def compare(repo: Path, board_path: Path, truth_dir: Path) -> dict:
    sys.path.insert(0, str(repo))
    from pcb_place.board import load_board

    config = json.loads((repo / "config.json").read_text(encoding="utf-8"))
    board = load_board(board_path, config)
    want = truth_pads(truth_dir)
    parts_side = match_by_position(want, placed_pads(board))
    export_side = match_by_position(want, ipcd356_pads(repo, board_path, config))
    return {
        "load_route": board.load_route,
        "from_export_ipcd356": {k: v for k, v in export_side.items() if "examples" not in k},
        "from_part_positions": {k: v for k, v in parts_side.items() if "examples" not in k},
        "export_mismatch_examples": export_side["mismatch_examples"],
        "export_unmatched_truth_examples": export_side["unmatched_truth_examples"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare pcb-place pad nets with KiCad ground truth.")
    parser.add_argument("--repo", required=True, type=Path, help="path to the pcbdesign repo")
    parser.add_argument("--board", required=True, type=Path, help="path to the .kicad_pcb file")
    parser.add_argument("--truth", required=True, type=Path, help="folder containing truth_pads.csv")
    args = parser.parse_args()
    result = compare(args.repo, args.board, args.truth)
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()
