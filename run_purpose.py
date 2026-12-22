"""pcb-place stage 3: rank a board's likely functional blocks from its parts list."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pcb_place import purpose_report
from pcb_place.kicad import KicadCliError
from pcb_place.netlist import NetlistError, components_from_board, read_netlist_file
from pcb_place.purpose import DEFAULT_UNKNOWN_THRESHOLD, classify
from pcb_place.purpose_rules import RulesError, load_rules


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    src = ap.add_argument_group("input (one is required; --netlist wins if both are given)")
    src.add_argument("--board", type=Path, help="KiCad board; parts come from its schematic or footprints")
    src.add_argument("--netlist", type=Path, help="KiCad .net (S-expression or XML) or prototype .json")
    ap.add_argument("--config", required=True, type=Path)
    ap.add_argument("--rules", type=Path, help="rule file (default: purpose.rules_file in the config)")
    ap.add_argument("--out", default=Path("out"), type=Path)
    args = ap.parse_args(argv)
    if args.board is None and args.netlist is None:
        ap.error("give --board or --netlist")

    try:
        config = json.loads(args.config.read_text())
    except (OSError, json.JSONDecodeError) as e:
        print(f"error: cannot read config {args.config}: {e}", file=sys.stderr)
        return 2
    pcfg = config.get("purpose", {})
    rules_path = args.rules
    if rules_path is None and pcfg.get("rules_file"):
        rules_path = args.config.parent / pcfg["rules_file"]
    threshold = float(pcfg.get("unknown_threshold", DEFAULT_UNKNOWN_THRESHOLD))

    try:
        rules = load_rules(rules_path)
        if args.netlist is not None:
            components = read_netlist_file(args.netlist)
        else:
            components = components_from_board(args.board, config, args.out)
    except (RulesError, NetlistError, KicadCliError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    result = classify({"components": components.components}, rules, threshold)
    doc = purpose_report.build(result, components, rules)
    jpath, mpath = purpose_report.write(args.out, doc)

    print(f"input route: {components.route}")
    for note in components.notes:
        print(f"  {note}")
    print(f"rules_version: {rules.version}")
    print(f"status: {result['status']} ({result['component_count']} components)")
    print(result["top_two_summary"])
    print(f"wrote {jpath} and {mpath}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
