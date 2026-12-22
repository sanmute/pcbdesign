"""Component lists for purpose classification.

Explicit files (--netlist):
- KiCad netlist (.net), S-expression ("kicadsexpr") or XML ("kicadxml") format;
- the JSON used by the board_purpose.py prototype: {"components": [{"ref", "value", "footprint"?}]}.

From a board (--board), tried in order:
1. kicad-cli sch export netlist on the schematic next to the board;
2. the board's footprint list through pcbnew, if it imports;
3. the board's footprint list read from the .kicad_pcb file itself.
"""
from __future__ import annotations

import json
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from . import kicad
from .sexpr import Node, parse


class NetlistError(ValueError):
    pass


@dataclass
class ComponentList:
    components: list[dict]
    route: str
    source: str
    notes: list[str] = field(default_factory=list)


def _comp(ref: str, value: str, footprint: str, description: str = "") -> dict:
    c = {"ref": ref, "value": value, "footprint": footprint}
    if description:
        c["description"] = description
    return c


def _atom(node: Node | None) -> str:
    if node is None or not node.atoms():
        return ""
    return str(node.atoms()[0])


def parse_kicad_sexpr_netlist(text: str) -> list[dict]:
    root = parse(text)
    if root.name != "export":
        raise NetlistError(f"not a KiCad netlist: root element is ({root.name} ...), expected (export ...)")
    comps = root.child("components")
    if comps is None:
        return []
    out = []
    for c in comps.children("comp"):
        lib = c.child("libsource")
        out.append(_comp(_atom(c.child("ref")), _atom(c.child("value")), _atom(c.child("footprint")),
                         _atom(lib.child("description")) if lib is not None else ""))
    return out


def parse_kicad_xml_netlist(text: str) -> list[dict]:
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        raise NetlistError(f"netlist XML does not parse: {e}") from None
    if root.tag != "export":
        raise NetlistError(f"not a KiCad netlist: root element is <{root.tag}>, expected <export>")
    out = []
    for c in root.iterfind("./components/comp"):
        lib = c.find("libsource")
        out.append(_comp(c.get("ref", ""), (c.findtext("value") or "").strip(),
                         (c.findtext("footprint") or "").strip(),
                         lib.get("description", "") if lib is not None else ""))
    return out


def parse_prototype_json(data: object) -> list[dict]:
    if not isinstance(data, dict) or not isinstance(data.get("components"), list):
        raise NetlistError('JSON input must be an object with a "components" list')
    out = []
    for n, c in enumerate(data["components"]):
        if not isinstance(c, dict):
            raise NetlistError(f"components[{n}] must be an object")
        out.append({k: str(v) for k, v in c.items() if k in ("ref", "value", "footprint", "description")})
    return out


def read_netlist_file(path: str | Path) -> ComponentList:
    path = Path(path)
    if not path.is_file():
        raise NetlistError(f"netlist file not found: {path}")
    text = path.read_text(encoding="utf-8")
    head = text.lstrip()[:1]
    if path.suffix.lower() == ".json" or head == "{":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise NetlistError(f"{path.name} is not valid JSON: {e}") from None
        return ComponentList(parse_prototype_json(data), "prototype JSON file", str(path))
    if head == "(":
        return ComponentList(parse_kicad_sexpr_netlist(text), "KiCad netlist file (S-expression)", str(path))
    if head == "<":
        return ComponentList(parse_kicad_xml_netlist(text), "KiCad netlist file (XML)", str(path))
    raise NetlistError(f"{path.name}: unrecognised format (expected a KiCad .net or a prototype .json)")


def export_schematic_netlist(cli: str, schematic: Path, out_path: Path) -> None:
    """kicad-cli sch export netlist --format kicadsexpr --output OUT SCHEMATIC"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run([cli, "sch", "export", "netlist", "--format", "kicadsexpr",
                           "--output", str(out_path), str(schematic)], capture_output=True, text=True)
    if proc.returncode != 0 or not out_path.is_file():
        raise NetlistError(f"kicad-cli sch export netlist failed: {(proc.stderr or proc.stdout).strip()}")


def _pcbnew_components(board: Path) -> list[dict]:
    import pcbnew  # raises ImportError when unavailable

    b = pcbnew.LoadBoard(str(board))
    return [_comp(fp.GetReference(), fp.GetValue(), str(fp.GetFPID().Format()))
            for fp in b.GetFootprints()]


def _board_file_components(board: Path) -> list[dict]:
    root = parse(board.read_text(encoding="utf-8"))
    if root.name != "kicad_pcb":
        raise NetlistError(f"{board.name} is not a KiCad board")
    out = []
    for fp in root.children("footprint"):
        fields = {}
        for p in fp.children("property"):
            a = p.atoms()
            if len(a) >= 2:
                fields[str(a[0]).lower()] = str(a[1])
        for t in fp.children("fp_text"):
            a = t.atoms()
            if len(a) >= 2 and a[0] in ("reference", "value"):
                fields.setdefault(str(a[0]), str(a[1]))
        lib_id = str(fp.atoms()[0]) if fp.atoms() else ""
        if fields.get("reference"):
            out.append(_comp(fields["reference"], fields.get("value", ""), lib_id))
    return out


def components_from_board(board: str | Path, config: dict, work_dir: Path) -> ComponentList:
    board = Path(board)
    if not board.is_file():
        raise NetlistError(f"board file not found: {board}")
    notes: list[str] = []

    schematic = board.with_suffix(".kicad_sch")
    if schematic.is_file():
        try:
            cli = kicad.find_kicad_cli(config.get("kicad_cli"))
            out = work_dir / "purpose_netlist.net"
            export_schematic_netlist(cli, schematic, out)
            comps = parse_kicad_sexpr_netlist(out.read_text(encoding="utf-8"))
            return ComponentList(comps, f"kicad-cli sch export netlist ({kicad.version(cli)}) from {schematic.name}",
                                 str(out), notes)
        except (kicad.KicadCliError, NetlistError) as e:
            notes.append(f"schematic export unavailable: {e}")
    else:
        notes.append(f"schematic export unavailable: no {schematic.name} next to the board")

    try:
        return ComponentList(_pcbnew_components(board), "pcbnew footprint list", str(board), notes)
    except ImportError as e:
        notes.append(f"pcbnew footprint list unavailable: pcbnew not importable ({e})")

    return ComponentList(_board_file_components(board), "board file footprint list (.kicad_pcb)",
                         str(board), notes)
