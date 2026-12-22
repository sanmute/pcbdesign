"""out/purpose.json and out/purpose.md. No timestamps, so equal inputs give equal files."""
from __future__ import annotations

import json
from pathlib import Path

from .netlist import ComponentList
from .purpose_rules import RuleSet

DISCLAIMER = ("Hand-written rules, untested on real boards: the ranking is a hypothesis "
              "based on part values and footprints, not a fact.")
MD_TOP_BLOCKS = 5
MD_EVIDENCE_ITEMS = 8


def _display_path(p: str | Path) -> str:
    p = Path(p)
    try:
        return str(p.resolve().relative_to(Path.cwd().resolve()))
    except ValueError:
        return str(p)


def build(result: dict, components: ComponentList, rules: RuleSet) -> dict:
    return {
        **result,
        "input": {
            "route": components.route,
            "source": _display_path(components.source),
            "notes": components.notes,
        },
        "rules": {
            "rules_version": rules.version,
            "file": _display_path(rules.path),
            "sha256": rules.sha256,
        },
        "disclaimer": DISCLAIMER,
    }


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def markdown(doc: dict) -> str:
    lines = [
        "# Board purpose",
        "",
        f"**Status: {doc['status']}.** {doc['top_two_summary']}",
        "",
        f"- Input route: {doc['input']['route']} (`{doc['input']['source']}`)",
        f"- Components: {doc['component_count']}",
        f"- Rules: version {doc['rules_version']} (`{doc['rules']['file']}`), "
        f"unknown below score {doc['threshold']:g}",
        "",
    ]
    ranking = doc["ranking"]
    if ranking:
        lines += ["| Rank | Block | Score | Share | Evidence |", "|---:|---|---:|---:|---|"]
        for n, e in enumerate(ranking[:MD_TOP_BLOCKS], start=1):
            ev = e["evidence"]
            shown = ", ".join(ev[:MD_EVIDENCE_ITEMS])
            if len(ev) > MD_EVIDENCE_ITEMS:
                shown += f", … ({len(ev) - MD_EVIDENCE_ITEMS} more)"
            lines.append(f"| {n} | {e['block']} | {e['score']:g} | {e['share'] * 100:.1f}% | {_cell(shown)} |")
        if len(ranking) > MD_TOP_BLOCKS:
            lines += ["", f"{len(ranking) - MD_TOP_BLOCKS} lower-ranked blocks are in purpose.json."]
    else:
        lines.append("No rule matched any component.")
    if doc["input"]["notes"]:
        lines += ["", "Input notes:"] + [f"- {n}" for n in doc["input"]["notes"]]
    lines += ["", f"_{DISCLAIMER}_"]
    return "\n".join(lines) + "\n"


def write(out_dir: Path, doc: dict) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    jpath, mpath = out_dir / "purpose.json", out_dir / "purpose.md"
    jpath.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    mpath.write_text(markdown(doc), encoding="utf-8")
    return jpath, mpath
