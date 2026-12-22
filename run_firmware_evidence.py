"""pcb-place firmware evidence: Ghidra analysis of a firmware image as extra evidence of board purpose."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pcb_place import firmware_report
from pcb_place.chip_profiles import ProfileError, load_profile
from pcb_place.firmware_evidence import (EvidenceRulesError, block_scores, check_vector_table, compare, evaluate,
                                         load_evidence_rules)
from pcb_place.firmware_image import FirmwareError, load_firmware
from pcb_place.ghidra import (DEFAULT_TIMEOUT_S, HEADLESS_CLASS, GhidraError, check_raw, display_args, find_ghidra,
                              run_ghidra)
from pcb_place.purpose_report import _display_path
from pcb_place.purpose_rules import RulesError, load_rules


def _config_path(config_path: Path, value: str | None) -> Path | None:
    return None if not value else config_path.parent / value


def _load_purpose(path: Path, config: dict, config_path: Path) -> tuple[dict, dict, list[str]]:
    try:
        purpose = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise FirmwareError(f"cannot read component ranking {path}: {e}") from None
    if not isinstance(purpose, dict) or not isinstance(purpose.get("ranking"), list):
        raise FirmwareError(f"{path} is not a purpose.json from run_purpose.py (no \"ranking\" list)")
    source = {
        "file": _display_path(path),
        "input": purpose.get("input", {}).get("source"),
        "rules_version": purpose.get("rules_version"),
    }
    try:
        rules = load_rules(_config_path(config_path, config.get("purpose", {}).get("rules_file")))
        order = [b.block for b in rules.blocks]
    except RulesError:
        order = [e["block"] for e in purpose["ranking"]]
    return purpose, source, order


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--firmware", required=True, type=Path, help="firmware file: raw .bin, ELF or Intel HEX")
    ap.add_argument("--profile", required=True, help="chip profile name from the chip profile file, e.g. stm32f103")
    ap.add_argument("--config", required=True, type=Path)
    ap.add_argument("--out", default=Path("out"), type=Path)
    ap.add_argument("--purpose", type=Path,
                    help="component ranking to compare with (default: <out>/purpose.json if it exists)")
    ap.add_argument("--raw", type=Path, help="reuse a firmware_raw.json for this image instead of running Ghidra")
    args = ap.parse_args(argv)

    try:
        config = json.loads(args.config.read_text())
    except (OSError, json.JSONDecodeError) as e:
        print(f"error: cannot read config {args.config}: {e}", file=sys.stderr)
        return 2
    fw_cfg = config.get("firmware", {})

    try:
        profile = load_profile(args.profile, _config_path(args.config, fw_cfg.get("chip_profiles")))
        rules = load_evidence_rules(_config_path(args.config, fw_cfg.get("evidence_rules")))
        image = load_firmware(args.firmware, profile)
        purpose_path = args.purpose or (args.out / "purpose.json")
        purpose = purpose_source = None
        component_blocks: list[str] = []
        if args.purpose is not None or purpose_path.is_file():
            purpose, purpose_source, component_blocks = _load_purpose(purpose_path, config, args.config)
    except (ProfileError, EvidenceRulesError, FirmwareError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    timeout = int(fw_cfg.get("ghidra_timeout_s", DEFAULT_TIMEOUT_S))
    min_len = int(fw_cfg.get("min_string_length", 6))
    try:
        if args.raw is not None:
            try:
                raw = json.loads(args.raw.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as e:
                raise GhidraError(f"cannot read raw JSON {args.raw}: {e}") from None
            check_raw(raw, image)
            args.out.mkdir(parents=True, exist_ok=True)
            out_raw = args.out / "firmware_raw.json"
            if args.raw.resolve() != out_raw.resolve():
                out_raw.write_text(json.dumps(raw, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            ghidra = {"run": False, "release": None,
                      "launch": f"not run: raw evidence reused from {_display_path(args.raw)}",
                      "analyzeHeadless_args": None}
            print(f"Ghidra not run: reusing {args.raw}")
        else:
            install = find_ghidra(fw_cfg)
            print(f"Ghidra {install.version} {install.release} at {install.root}; analysing {image.source.name} "
                  f"({len(image.data)} bytes at 0x{image.base:08X})")
            raw = run_ghidra(install, image, profile, args.out, min_len, timeout)
            ghidra = {"run": True, "release": install.release,
                      "launch": f"PyGhidra: python -m pyghidra.ghidra_launch {HEADLESS_CLASS} "
                                "(what support/pyghidraRun -H runs)",
                      "analyzeHeadless_args": display_args(profile, timeout)}
    except GhidraError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    ghidra["raw_json"] = _display_path(args.out / "firmware_raw.json")

    vector_check = check_vector_table(raw, profile)
    evaluation = evaluate(raw, rules)
    ranking = block_scores(evaluation["fired"], rules)
    comparison = compare(ranking, purpose, component_blocks)
    doc = firmware_report.build(image, profile, raw, ghidra, rules, evaluation, ranking, comparison,
                                purpose_source, vector_check)
    jpath, mpath = firmware_report.write(args.out, doc)

    print(f"chip profile: {profile.name} ({profile.processor} at 0x{profile.load_base:08X}); "
          f"evidence rules {rules.version}")
    print(f"load address check: {'passed' if vector_check['ok'] else 'FAILED'}")
    for f in evaluation["fired"]:
        print(f"  {f['flag']:<20} weight {f['weight']:<4g} {f['strongest']}")
    print(doc["summary"])
    if purpose_source:
        print(f"compared with component ranking in {purpose_source['file']}")
    print(f"wrote {jpath} and {mpath}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
