"""out/firmware_evidence.json and out/firmware_evidence.md.

No timestamps, timings or temporary paths, so the same input gives the same
files. Firmware block scores sit in their own "firmware_evidence" section;
purpose.json and the component scores are only read, never written.
"""
from __future__ import annotations

import json
from pathlib import Path

from .chip_profiles import ChipProfile
from .firmware_evidence import EvidenceRules
from .firmware_image import FirmwareImage
from .purpose_report import _display_path

DISCLAIMER = ("Hand-written heuristics on Ghidra's automatic analysis, untested on real firmware: a peripheral "
              "reference or a part name in a string is a hint, not proof. Check the evidence addresses in Ghidra.")
SEPARATION_NOTE = ("Firmware scores are reported next to the component ranking only. They are not added to "
                   "purpose.json or to the component scores until that change is approved.")
MD_TOP_FLAGS = 8


FORMAT_NAMES = {"bin": "raw binary", "elf": "ELF", "hex": "Intel HEX"}


def format_size(n: int) -> str:
    """Metric (SI) sizes: 1 kB = 1000 bytes."""
    if n < 1000:
        return f"{n} bytes"
    if n < 1_000_000:
        return f"{n / 1e3:.1f} kB"
    return f"{n / 1e6:.1f} MB"


def _count(n: int, unit: str) -> str:
    return f"{n} {unit[:-1] if n == 1 else unit}"


def _summary(ranking: list[dict], fired: list[dict]) -> str:
    if not fired:
        return "No firmware evidence flag fired."
    if not ranking:
        return f"{len(fired)} flag{'s' if len(fired) != 1 else ''} fired, none tied to a block."
    parts = [f"{e['block']} (score {e['score']:g}, {e['share'] * 100:.0f}%)" for e in ranking[:2]]
    return "Firmware evidence points to " + (" then ".join(parts) if len(parts) == 2 else parts[0]) + "."


def build(image: FirmwareImage, profile: ChipProfile, raw: dict, ghidra: dict, rules: EvidenceRules,
          evaluation: dict, ranking: list[dict], comparison: list[dict], purpose_source: dict | None,
          vector_check: dict) -> dict:
    prog = raw["program"]
    fired = evaluation["fired"]
    return {
        "status": "ok" if fired else "no_evidence",
        "summary": _summary(ranking, fired),
        "firmware": {
            "file": _display_path(image.source),
            "format": image.file_format,
            "file_size_bytes": image.file_size,
            "file_sha256": image.file_sha256,
            "image_size_bytes": len(image.data),
            "image_sha256": image.sha256,
            "load_base": f"0x{image.base:08X}",
            "notes": image.notes,
        },
        "chip_profile": {**profile.summary(), "file": _display_path(profile.source)},
        "ghidra": {
            "version": raw["ghidra_version"],
            **ghidra,
            "language_id": prog["language_id"],
            "compiler_spec": prog["compiler_spec"],
            "functions": prog["function_count"],
            "instructions": prog["instruction_count"],
            "strings_found": len(raw["strings"]),
            "min_string_length": raw.get("min_string_length"),
        },
        "load_address_check": vector_check,
        "rules": {"rules_version": rules.version, "file": _display_path(rules.path), "sha256": rules.sha256},
        "flags": fired,
        "flags_not_fired": evaluation["not_fired"],
        "firmware_evidence": {
            "note": SEPARATION_NOTE,
            "block_ranking": ranking,
            "component_ranking_source": purpose_source,
            "comparison": comparison,
        },
        "disclaimer": DISCLAIMER,
    }


def _cell(text) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _rank(rank, score) -> str:
    return "–" if rank is None else f"{rank} ({score:g})"


def markdown(doc: dict) -> str:
    fw, prof, gh, vc = doc["firmware"], doc["chip_profile"], doc["ghidra"], doc["load_address_check"]
    fired = doc["flags"]
    lines = [
        "# Firmware evidence",
        "",
        f"**{len(fired)} flag{'s' if len(fired) != 1 else ''} fired.** {doc['summary']}",
        "",
        f"- Firmware: `{fw['file']}` ({FORMAT_NAMES[fw['format']]}, {format_size(fw['file_size_bytes'])}), "
        f"image sha256 `{fw['image_sha256'][:16]}…`",
        f"- Chip profile: {prof['name']}, Ghidra processor `{prof['processor']}`, load base {prof['load_base']}",
        f"- Ghidra {gh['version']}: {gh['functions']} functions, {gh['instructions']} instructions, "
        f"{gh['strings_found']} strings of at least {gh['min_string_length']} characters",
        f"- Load address check: {'passed' if vc['ok'] else '**FAILED**, so the evidence below is suspect'}"
        f" ({'; '.join(vc['checks'])})",
        f"- Rules: version {doc['rules']['rules_version']} (`{doc['rules']['file']}`)",
        "",
    ]
    if fw["notes"]:
        lines += ["Input notes:"] + [f"- {n}" for n in fw["notes"]] + [""]
    if fired:
        lines += ["## Top flags", "", "| Flag | Weight | Block | Found | Strongest evidence |", "|---|---:|---|---:|---|"]
        for f in fired[:MD_TOP_FLAGS]:
            lines.append(f"| {f['flag']} | {f['weight']:g} | {f['block'] or '–'} | {_count(f['count'], f['unit'])} | "
                         f"{_cell(f['strongest'])} |")
        if len(fired) > MD_TOP_FLAGS:
            lines += ["", f"{len(fired) - MD_TOP_FLAGS} more fired flags are in firmware_evidence.json."]
        lines.append("")
    not_fired = [n["flag"] for n in doc["flags_not_fired"]]
    if not_fired:
        lines += [f"Did not fire: {', '.join(not_fired)}.", ""]

    fe = doc["firmware_evidence"]
    lines += ["## firmware_evidence: next to the component ranking", "", fe["note"], ""]
    src = fe["component_ranking_source"]
    if src:
        lines += [f"Component ranking from `{src['file']}` (input `{src['input']}`, rules {src['rules_version']}). "
                  "Make sure it describes the same board as the firmware.", ""]
    else:
        lines += ["No component ranking was found (run run_purpose.py first, or pass --purpose), so only "
                  "firmware scores are shown.", ""]
    if fe["comparison"]:
        lines += ["| Block | Component rank (score) | Firmware rank (score) | Seen in |", "|---|---:|---:|---|"]
        for r in fe["comparison"]:
            lines.append(f"| {r['block']} | {_rank(r['component_rank'], r['component_score'])} | "
                         f"{_rank(r['firmware_rank'], r['firmware_score'])} | {r['seen_in']} |")
    else:
        lines.append("No block to compare.")
    lines += ["", f"_{doc['disclaimer']}_"]
    return "\n".join(lines) + "\n"


def write(out_dir: Path, doc: dict) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    jpath, mpath = out_dir / "firmware_evidence.json", out_dir / "firmware_evidence.md"
    jpath.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    mpath.write_text(markdown(doc), encoding="utf-8")
    return jpath, mpath
