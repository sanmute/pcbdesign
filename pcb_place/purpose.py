"""Rule-based board purpose classification (stage 3).

Each component's text (the rule set's match_fields, by default value and
footprint) is tested against every functional block. A block that matches
adds its weight once per component, however many of its patterns match.
Blocks are ranked by score; ties keep the order of the rule file.

The rules are hand-written and untested on real boards: the result is a
ranked hypothesis, not a fact.
"""
from __future__ import annotations

from .purpose_rules import RuleSet, load_rules

DEFAULT_UNKNOWN_THRESHOLD = 2.0


def _component_text(component: dict, fields: tuple[str, ...]) -> str:
    return " ".join(str(component.get(f, "")) for f in fields)


def top_two_summary(ranking: list[dict], status: str, threshold: float) -> str:
    if not ranking:
        return "No functional block matched (status unknown)."
    parts = [f"{e['block']} (score {e['score']:g}, {e['share'] * 100:.0f}%)" for e in ranking[:2]]
    line = "Top blocks: " + (" then ".join(parts) if len(parts) == 2 else f"{parts[0]}, no second block")
    if status == "unknown":
        line += f"; top score below threshold {threshold:g}, status unknown"
    return line + "."


def classify(board: dict, rules: RuleSet | None = None,
             threshold: float = DEFAULT_UNKNOWN_THRESHOLD) -> dict:
    rules = rules if rules is not None else load_rules()
    components = board.get("components", []) or []
    order = {b.block: n for n, b in enumerate(rules.blocks)}
    scores: dict[str, float] = {}
    evidence: dict[str, list[str]] = {}
    for component in components:
        text = _component_text(component, rules.match_fields)
        for rule in rules.blocks:
            if rule.regex.search(text):
                scores[rule.block] = scores.get(rule.block, 0.0) + rule.weight
                evidence.setdefault(rule.block, []).append(
                    f"{component.get('ref', '?')}: {component.get('value', '')}")

    total = sum(scores.values())
    ranked = sorted(scores, key=lambda b: (-scores[b], order[b]))
    ranking = [
        {"block": b, "score": round(scores[b], 2), "share": round(scores[b] / total, 3), "evidence": evidence[b]}
        for b in ranked
    ]
    top = scores[ranked[0]] if ranked else 0.0
    status = "ok" if top >= threshold else "unknown"
    return {
        "status": status,
        "component_count": len(components),
        "ranking": ranking,
        "top_two_summary": top_two_summary(ranking, status, threshold),
        "rules_version": rules.version,
        "threshold": threshold,
    }
