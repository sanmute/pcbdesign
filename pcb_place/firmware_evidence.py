"""Turn the Ghidra raw evidence JSON into named firmware evidence flags.

Rules live in firmware/evidence_rules.json. A peripheral flag fires when
code references the named peripherals at least min_references times
(distinct referencing addresses, optionally only at given register offsets).
A string flag fires when any extracted string matches one of its patterns.
Each flag fires at most once and adds its weight to its block.

The firmware block scores are kept apart from the component classifier:
compare() lines them up next to the component ranking but never changes it.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .chip_profiles import ChipProfile, hexaddr

DEFAULT_RULES_PATH = Path(__file__).resolve().parent.parent / "firmware" / "evidence_rules.json"
KINDS = ("peripheral", "string")
MAX_SITES = 10
MAX_STRING_HITS = 10


class EvidenceRulesError(ValueError):
    pass


@dataclass(frozen=True)
class FlagRule:
    flag: str
    kind: str
    weight: float
    block: str | None
    note: str
    groups: tuple[str, ...] = ()
    peripherals: tuple[str, ...] = ()
    register_offsets: tuple[int, ...] | None = None
    min_references: int = 1
    patterns: tuple[str, ...] = ()
    regex: re.Pattern | None = None


@dataclass(frozen=True)
class EvidenceRules:
    version: str
    flags: tuple[FlagRule, ...]
    path: Path
    sha256: str


def _str_list(value, where: str, field: str, required: bool) -> tuple[str, ...]:
    if value is None and not required:
        return ()
    if not isinstance(value, list) or not value or not all(isinstance(v, str) and v for v in value):
        raise EvidenceRulesError(f"{where}: \"{field}\" must be a non-empty list of strings")
    return tuple(value)


def load_evidence_rules(path: str | Path | None = None) -> EvidenceRules:
    path = Path(path) if path is not None else DEFAULT_RULES_PATH
    if not path.is_file():
        raise EvidenceRulesError(f"evidence rule file not found: {path}")
    raw = path.read_bytes()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise EvidenceRulesError(f"evidence rule file {path.name} is not valid JSON: {e}") from None
    if not isinstance(data, dict):
        raise EvidenceRulesError(f"evidence rule file {path.name}: top level must be an object")
    version = data.get("rules_version")
    if not isinstance(version, str) or not version.strip():
        raise EvidenceRulesError(f"evidence rule file {path.name}: missing \"rules_version\" string")
    entries = data.get("flags")
    if not isinstance(entries, list) or not entries:
        raise EvidenceRulesError(f"evidence rule file {path.name}: \"flags\" must be a non-empty list")

    rules: list[FlagRule] = []
    seen: set[str] = set()
    for n, e in enumerate(entries):
        where = f"evidence rule file {path.name}, flags[{n}]"
        if not isinstance(e, dict):
            raise EvidenceRulesError(f"{where}: must be an object")
        flag = e.get("flag")
        if not isinstance(flag, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", flag):
            raise EvidenceRulesError(f"{where}: \"flag\" must be a lower_snake_case name")
        if flag in seen:
            raise EvidenceRulesError(f"{where}: flag {flag!r} is defined twice")
        seen.add(flag)
        where += f" ({flag})"
        kind = e.get("kind")
        if kind not in KINDS:
            raise EvidenceRulesError(f"{where}: \"kind\" must be one of {', '.join(KINDS)}")
        weight = e.get("weight")
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or weight <= 0:
            raise EvidenceRulesError(f"{where}: \"weight\" must be a positive number")
        if "block" not in e:
            raise EvidenceRulesError(f"{where}: \"block\" is required (a block name, or null for none)")
        block = e["block"]
        if block is not None and (not isinstance(block, str) or not block):
            raise EvidenceRulesError(f"{where}: \"block\" must be a block name or null")
        note = str(e.get("note", ""))

        if kind == "peripheral":
            groups = _str_list(e.get("groups"), where, "groups", required=True)
            names = _str_list(e.get("peripherals"), where, "peripherals", required=False)
            offsets = e.get("register_offsets")
            if offsets is not None and (not isinstance(offsets, list) or not offsets or not all(
                    isinstance(o, int) and not isinstance(o, bool) and o >= 0 for o in offsets)):
                raise EvidenceRulesError(f"{where}: \"register_offsets\" must be a non-empty list of byte offsets")
            min_refs = e.get("min_references", 1)
            if isinstance(min_refs, bool) or not isinstance(min_refs, int) or min_refs < 1:
                raise EvidenceRulesError(f"{where}: \"min_references\" must be an integer of at least 1")
            rules.append(FlagRule(flag, kind, float(weight), block, note, groups=groups, peripherals=names,
                                  register_offsets=None if offsets is None else tuple(offsets),
                                  min_references=min_refs))
        else:
            patterns = _str_list(e.get("patterns"), where, "patterns", required=True)
            for p in patterns:
                try:
                    re.compile(p)
                except re.error as err:
                    raise EvidenceRulesError(f"{where}: bad pattern {p!r}: {err}") from None
            regex = re.compile("|".join(f"(?:{p})" for p in patterns), re.IGNORECASE)
            rules.append(FlagRule(flag, kind, float(weight), block, note, patterns=patterns, regex=regex))
    return EvidenceRules(version.strip(), tuple(rules), path, hashlib.sha256(raw).hexdigest())


def _peripheral_evidence(rule: FlagRule, raw: dict) -> list[dict]:
    items = []
    for name, info in sorted(raw["peripherals"].items(), key=lambda kv: (kv[1]["base"], kv[0])):
        if info["group"] not in rule.groups or (rule.peripherals and name not in rule.peripherals):
            continue
        refs = info["references"]
        if rule.register_offsets is not None:
            refs = [r for r in refs if r["register_offset"] in rule.register_offsets]
        sites = sorted({r["from"] for r in refs})
        if not sites:
            continue
        items.append({
            "peripheral": name,
            "group": info["group"],
            "base": info["base"],
            "references": len(sites),
            "registers": sorted({r["to"] for r in refs}),
            "functions": sorted({r["function"] for r in refs if r.get("function")}),
            "sites": sites[:MAX_SITES],
        })
    items.sort(key=lambda i: (-i["references"], i["base"]))
    return items


def _string_evidence(rule: FlagRule, raw: dict) -> list[dict]:
    hits = []
    for s in raw["strings"]:
        m = rule.regex.search(s["text"])
        if m:
            hits.append({
                "address": s["address"],
                "string": s["text"],
                "match": m.group(0),
                "references": s.get("reference_count", 0),
                "referenced_from": s.get("referenced_from", [])[:MAX_SITES],
            })
    hits.sort(key=lambda h: (-h["references"], h["address"]))
    return hits


def describe(item: dict) -> str:
    """One line for the strongest evidence item of a flag."""
    if "peripheral" in item:
        return (f"{item['peripheral']} at {item['base']}: {item['references']} referencing "
                f"instruction{'s' if item['references'] != 1 else ''}, first at {item['sites'][0]}")
    refs = item["references"]
    where = f"referenced from {item['referenced_from'][0]}" if refs else "not referenced by analysed code"
    return f"\"{item['string']}\" at {item['address']} ({where})"


def evaluate(raw: dict, rules: EvidenceRules) -> dict:
    """Fired flags (strongest first) and the rules that did not fire."""
    fired, not_fired = [], []
    for order, rule in enumerate(rules.flags):
        if rule.kind == "peripheral":
            items = _peripheral_evidence(rule, raw)
            total = sum(i["references"] for i in items)
            ok = total >= rule.min_references
            count, unit = total, "references"
        else:
            items = _string_evidence(rule, raw)
            ok = bool(items)
            count, unit = len(items), "strings"
        if not ok:
            not_fired.append({"flag": rule.flag, "kind": rule.kind, "found": count, "unit": unit})
            continue
        fired.append({
            "flag": rule.flag,
            "kind": rule.kind,
            "weight": rule.weight,
            "block": rule.block,
            "count": count,
            "unit": unit,
            "strongest": describe(items[0]),
            "evidence": items if rule.kind == "peripheral" else items[:MAX_STRING_HITS],
            "note": rule.note,
            "_order": order,
        })
    fired.sort(key=lambda f: (-f["weight"], f["_order"]))
    for f in fired:
        del f["_order"]
    return {"fired": fired, "not_fired": not_fired}


def block_scores(fired: list[dict], rules: EvidenceRules) -> list[dict]:
    order = {}
    for rule in rules.flags:
        if rule.block is not None:
            order.setdefault(rule.block, len(order))
    scores: dict[str, float] = {}
    flags: dict[str, list[str]] = {}
    for f in fired:
        if f["block"] is not None:
            scores[f["block"]] = scores.get(f["block"], 0.0) + f["weight"]
            flags.setdefault(f["block"], []).append(f["flag"])
    total = sum(scores.values())
    ranked = sorted(scores, key=lambda b: (-scores[b], order[b]))
    return [{"block": b, "score": round(scores[b], 2), "share": round(scores[b] / total, 3), "flags": flags[b]}
            for b in ranked]


def compare(ranking: list[dict], purpose: dict | None, component_blocks: list[str]) -> list[dict]:
    """Firmware scores next to the component ranking, one row per block. Reads purpose, never changes it."""
    comp = {}
    if purpose is not None:
        comp = {e["block"]: (n, e["score"]) for n, e in enumerate(purpose.get("ranking", []), start=1)}
    fw = {e["block"]: (n, e["score"]) for n, e in enumerate(ranking, start=1)}
    blocks = [b for b in component_blocks if b in comp or b in fw]
    blocks += [b for b in (e["block"] for e in ranking) if b not in blocks]
    blocks += [b for b in comp if b not in blocks]
    rows = []
    for b in blocks:
        c, f = comp.get(b), fw.get(b)
        if purpose is None:
            seen = "firmware only" if b not in component_blocks else "not compared"
        elif c and f:
            seen = "both"
        elif c:
            seen = "components only"
        else:
            seen = "firmware only"
        rows.append({
            "block": b,
            "component_rank": c[0] if c else None,
            "component_score": c[1] if c else None,
            "firmware_rank": f[0] if f else None,
            "firmware_score": f[1] if f else None,
            "seen_in": seen,
        })
    rows.sort(key=lambda r: (r["component_rank"] or 999, r["firmware_rank"] or 999, r["block"]))
    return rows


def check_vector_table(raw: dict, profile: ChipProfile) -> dict:
    """Sanity check on the load address: initial SP in SRAM, handlers odd (Thumb) and inside the image."""
    words = [int(w, 16) for w in raw.get("vector_table", [])]
    size = raw["program"]["image_size_bytes"]
    lo, hi = profile.load_base, profile.load_base + size
    checks, ok = [], True
    if len(words) < 2:
        return {"ok": False, "words": raw.get("vector_table", []),
                "checks": ["image is shorter than the first two vector table words"]}
    sp, reset = words[0], words[1]
    if profile.sram_base is not None:
        top = profile.sram_base + profile.sram_size
        good = profile.sram_base < sp <= top
        ok &= good
        checks.append(f"initial SP {hexaddr(sp)} {'is' if good else 'is NOT'} in SRAM "
                      f"{hexaddr(profile.sram_base)}..{hexaddr(top)}")
    good = bool(reset & 1) and lo <= (reset & ~1) < hi
    ok &= good
    checks.append(f"reset handler {hexaddr(reset)} {'is' if good else 'is NOT'} a Thumb address inside the image "
                  f"{hexaddr(lo)}..{hexaddr(hi)}")
    bad = [hexaddr(w) for w in words[2:] if w and not (w & 1 and lo <= (w & ~1) < hi)]
    if bad:
        ok = False
        checks.append(f"exception vectors outside the image or not Thumb: {', '.join(bad)}")
    else:
        checks.append(f"exception vectors 2..{len(words) - 1} are zero or Thumb addresses inside the image")
    return {"ok": ok, "words": raw["vector_table"], "checks": checks}
