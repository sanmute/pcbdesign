"""Load and validate purpose_rules.json, the rule set for board purpose classification."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

DEFAULT_RULES_PATH = Path(__file__).resolve().parent.parent / "purpose_rules.json"
_ALLOWED_FIELDS = {"value", "footprint", "ref", "description"}


class RulesError(ValueError):
    pass


@dataclass(frozen=True)
class BlockRule:
    """One functional block: matches a component if any of its patterns does."""
    block: str
    weight: float
    patterns: tuple[str, ...]
    regex: re.Pattern


@dataclass(frozen=True)
class RuleSet:
    version: str
    match_fields: tuple[str, ...]
    blocks: tuple[BlockRule, ...]
    path: Path
    sha256: str


def load_rules(path: str | Path | None = None) -> RuleSet:
    path = Path(path) if path is not None else DEFAULT_RULES_PATH
    if not path.is_file():
        raise RulesError(f"rule file not found: {path}")
    raw = path.read_bytes()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise RulesError(f"rule file {path.name} is not valid JSON: {e}") from None
    if not isinstance(data, dict):
        raise RulesError(f"rule file {path.name}: top level must be an object")

    version = data.get("rules_version")
    if not isinstance(version, str) or not version.strip():
        raise RulesError(f"rule file {path.name}: missing \"rules_version\" string")

    fields = data.get("match_fields", ["value", "footprint"])
    if not isinstance(fields, list) or not fields or not set(fields) <= _ALLOWED_FIELDS:
        raise RulesError(f"rule file {path.name}: \"match_fields\" must be a non-empty list drawn from "
                         f"{sorted(_ALLOWED_FIELDS)}")

    entries = data.get("blocks")
    if not isinstance(entries, list) or not entries:
        raise RulesError(f"rule file {path.name}: \"blocks\" must be a non-empty list")

    blocks: list[BlockRule] = []
    seen: set[str] = set()
    for n, entry in enumerate(entries):
        where = f"rule file {path.name}, blocks[{n}]"
        if not isinstance(entry, dict):
            raise RulesError(f"{where}: must be an object")
        name = entry.get("block")
        if not isinstance(name, str) or not name:
            raise RulesError(f"{where}: missing \"block\" name")
        if name in seen:
            raise RulesError(f"{where}: block {name!r} is defined twice")
        seen.add(name)
        weight = entry.get("weight")
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or weight <= 0:
            raise RulesError(f"{where} ({name}): \"weight\" must be a positive number")
        patterns = entry.get("patterns")
        if not isinstance(patterns, list) or not patterns or not all(isinstance(p, str) and p for p in patterns):
            raise RulesError(f"{where} ({name}): \"patterns\" must be a non-empty list of strings")
        for p in patterns:
            try:
                re.compile(p)
            except re.error as e:
                raise RulesError(f"{where} ({name}): bad pattern {p!r}: {e}") from None
        regex = re.compile("|".join(f"(?:{p})" for p in patterns), re.IGNORECASE)
        blocks.append(BlockRule(name, float(weight), tuple(patterns), regex))

    return RuleSet(version.strip(), tuple(fields), tuple(blocks), path, hashlib.sha256(raw).hexdigest())
