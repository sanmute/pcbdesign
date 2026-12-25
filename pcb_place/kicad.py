"""Thin wrappers around kicad-cli: locate it, export data, run DRC."""
from __future__ import annotations

import csv
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

INCH = 25.4

_CANDIDATE_PATHS = [
    "~/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli",
    "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli",
    "/usr/bin/kicad-cli",
    "/usr/local/bin/kicad-cli",
    r"C:\Program Files\KiCad\bin\kicad-cli.exe",
]


class KicadCliError(RuntimeError):
    pass


def find_kicad_cli(configured: str | None = None) -> str:
    """Return a kicad-cli path: config value, $KICAD_CLI, PATH, then known install dirs."""
    for cand in (configured, os.environ.get("KICAD_CLI")):
        if cand:
            p = Path(cand).expanduser()
            if p.is_file():
                return str(p)
            raise KicadCliError(f"kicad-cli not found at configured path {cand!r}")
    on_path = shutil.which("kicad-cli")
    if on_path:
        return on_path
    for cand in _CANDIDATE_PATHS:
        p = Path(cand).expanduser()
        if p.is_file():
            return str(p)
    raise KicadCliError(
        "kicad-cli not found. Install KiCad 8+ or set \"kicad_cli\" in config.json / $KICAD_CLI."
    )


def _run(cli: str, args: list[str]) -> subprocess.CompletedProcess:
    proc = subprocess.run([cli, *args], capture_output=True, text=True)
    return proc


def version(cli: str) -> str:
    return _run(cli, ["version"]).stdout.strip()


@dataclass
class PosRow:
    ref: str
    value: str
    package: str
    x: float  # board coordinates, mm, Y down (same as the .kicad_pcb file)
    y: float
    rot: float  # degrees, counter-clockwise as seen from the top
    side: str  # "top" or "bottom"


@dataclass
class PadRow:
    net: str
    ref: str
    pin: str
    x: float  # board coordinates, mm, Y down
    y: float
    access: str  # "top", "bottom" or "both"


def export_positions(cli: str, board: Path) -> list[PosRow]:
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "pos.csv"
        proc = _run(cli, ["pcb", "export", "pos", "--format", "csv", "--units", "mm",
                          "--side", "both", "--output", str(out), str(board)])
        if proc.returncode != 0 or not out.exists():
            raise KicadCliError(f"kicad-cli pcb export pos failed: {proc.stderr or proc.stdout}")
        return parse_pos_csv(out.read_text())


def parse_pos_csv(text: str) -> list[PosRow]:
    rows = []
    for r in csv.DictReader(text.splitlines()):
        rows.append(PosRow(
            ref=r["Ref"], value=r["Val"], package=r["Package"],
            # The position file is Y-up; flip back to board coordinates.
            x=float(r["PosX"]), y=-float(r["PosY"]),
            rot=float(r["Rot"]) % 360.0, side=r["Side"].strip().lower(),
        ))
    return rows


def export_ipcd356(cli: str, board: Path) -> list[PadRow]:
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "board.d356"
        proc = _run(cli, ["pcb", "export", "ipcd356", "--output", str(out), str(board)])
        if proc.returncode != 0 or not out.exists():
            raise KicadCliError(f"kicad-cli pcb export ipcd356 failed: {proc.stderr or proc.stdout}")
        rows = parse_ipcd356(out.read_text())
    # The export measures from the board's drill/place origin; positions and the file do not.
    dx, dy = aux_origin(Path(board).read_text(encoding="utf-8"))
    return [replace(r, x=r.x + dx, y=r.y + dy) for r in rows]


def aux_origin(board_text: str) -> tuple[float, float]:
    m = re.search(r"\(aux_axis_origin\s+(-?[\d.]+)\s+(-?[\d.]+)\)", board_text)
    return (float(m.group(1)), float(m.group(2))) if m else (0.0, 0.0)


_XY = re.compile(r"X([+-]?\d+)Y([+-]?\d+)")


def parse_ipcd356(text: str) -> list[PadRow]:
    """Parse the pad records (317 through-hole, 327 SMD) of an IPC-D-356A file.

    Units: CUST 0/2 are 0.0001 inch, CUST 1 is 0.001 mm. Coordinates are Y-up.
    Net names longer than 14 characters appear through "P  NNAMEn" aliases.
    """
    scale = 0.0001 * INCH
    aliases: dict[str, str] = {}
    rows: list[PadRow] = []
    for line in text.splitlines():
        if line.startswith("P  UNITS"):
            parts = line.split()
            if len(parts) >= 4 and parts[2] == "CUST" and parts[3] == "1":
                scale = 0.001
        elif line.startswith("P  NNAME"):
            parts = line[3:].split(None, 1)
            if len(parts) == 2:
                aliases[parts[0]] = parts[1].strip()
        elif line[:3] in ("317", "327"):
            net = line[3:17].strip()
            net = aliases.get(net, net)
            ref = line[20:26].strip()
            if ref == "VIA":
                continue
            pin = line[27:31].strip()
            access_code = line[39:41]
            m = _XY.search(line, 41)
            if not m:
                raise KicadCliError(f"unparseable IPC-D-356 record: {line!r}")
            access = {"01": "top", "02": "bottom"}.get(access_code, "both")
            rows.append(PadRow(net=net, ref=ref, pin=pin,
                               x=int(m.group(1)) * scale, y=-int(m.group(2)) * scale,
                               access=access))
    return rows


@dataclass
class DrcResult:
    errors_by_type: dict[str, int]
    error_count: int
    warning_count: int
    unconnected_count: int
    report_path: str

    def to_dict(self) -> dict:
        return {
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "unconnected_count": self.unconnected_count,
            "errors_by_type": dict(sorted(self.errors_by_type.items())),
            "report": self.report_path,
        }


def run_drc(cli: str, board: Path, report_path: Path, save: bool = False) -> DrcResult:
    """Run kicad-cli DRC and count violations by severity.

    "Errors" are violations of severity "error". Unconnected items (ratsnest)
    are counted separately: placement without routing always leaves some.
    """
    proc = _run(cli, ["pcb", "drc", "--format", "json", "--severity-all", "--units", "mm",
                      "--refill-zones", *(["--save-board"] if save else []),
                      "--output", str(report_path), str(board)])
    if not report_path.exists():
        raise KicadCliError(f"kicad-cli pcb drc failed: {proc.stderr or proc.stdout}")
    data = json.loads(report_path.read_text())
    by_type: dict[str, int] = {}
    warnings = 0
    for v in data.get("violations", []):
        if v.get("severity") == "error":
            by_type[v["type"]] = by_type.get(v["type"], 0) + 1
        elif v.get("severity") == "warning":
            warnings += 1
    return DrcResult(
        errors_by_type=by_type,
        error_count=sum(by_type.values()),
        warning_count=warnings,
        unconnected_count=len(data.get("unconnected_items", [])),
        report_path=str(report_path),
    )
