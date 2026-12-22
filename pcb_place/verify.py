"""Check a candidate board: kicad-cli DRC against the original, plus a re-load check."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import kicad
from .board import Board, rotate
from .objective import State


@dataclass
class Verification:
    accepted: bool
    reason: str
    drc_before: kicad.DrcResult
    drc_after: kicad.DrcResult
    added_errors: dict[str, int]
    api_drc: dict
    reload_check: dict

    def to_dict(self) -> dict:
        return {
            "accepted": self.accepted,
            "reason": self.reason,
            "drc_before": self.drc_before.to_dict(),
            "drc_after": self.drc_after.to_dict(),
            "added_errors_by_type": self.added_errors,
            "api_drc": self.api_drc,
            "reload_check": self.reload_check,
        }


def compare_drc(before: kicad.DrcResult, after: kicad.DrcResult) -> dict[str, int]:
    """Error types whose count went up, with the increase. Empty means no new errors."""
    added = {}
    for t, n in after.errors_by_type.items():
        d = n - before.errors_by_type.get(t, 0)
        if d > 0:
            added[t] = d
    return dict(sorted(added.items()))


def api_drc(board_path: Path) -> dict:
    """Second DRC signal through pcbnew, when it imports in this interpreter."""
    try:
        import pcbnew
    except ImportError as e:
        return {"status": "skipped", "reason": f"pcbnew not importable: {e}"}
    report = board_path.with_suffix(".api_drc.rpt")
    try:
        b = pcbnew.LoadBoard(str(board_path))
        ok = pcbnew.WriteDRCReport(b, str(report), pcbnew.EDA_UNITS_MM, True)
    except Exception as e:  # noqa: BLE001  (any API failure just means no second signal)
        return {"status": "failed", "reason": f"{type(e).__name__}: {e}"}
    if not ok or not report.exists():
        return {"status": "failed", "reason": "WriteDRCReport returned no report"}
    m = re.search(r"Found (\d+) DRC violations", report.read_text())
    return {"status": "ok", "violation_count": int(m.group(1)) if m else None, "report": str(report)}


def reload_check(cli: str, candidate: Path, board: Board, state: State) -> dict:
    """Re-export the written candidate with kicad-cli and compare it with the model.

    Proves the writer put every footprint and pad where the optimizer intended,
    using KiCad's own reading of the file rather than our parser.
    """
    pos = {r.ref: r for r in kicad.export_positions(cli, candidate)}
    pads: dict[tuple[str, str], list] = {}
    for r in kicad.export_ipcd356(cli, candidate):
        pads.setdefault((r.ref, r.pin), []).append((r.x, r.y))
    fp_err, rot_err, pad_err, missing = 0.0, 0.0, 0.0, []
    for i, p in enumerate(board.parts):
        r = pos.get(p.ref)
        if r is None:
            missing.append(p.ref)
            continue
        fp_err = max(fp_err, float(np.hypot(r.x - state.x[i], r.y - state.y[i])))
        rot_err = max(rot_err, abs(((r.rot - state.rot[i]) + 180) % 360 - 180))
        if len(p.pad_local):
            want = rotate(p.pad_local, state.rot[i]) + (state.x[i], state.y[i])
            for (wx, wy), pin in zip(want, p.pad_pin):
                got = pads.get((p.ref, pin))
                if not got:
                    missing.append(f"{p.ref}.{pin}")
                    continue
                pad_err = max(pad_err, min(float(np.hypot(gx - wx, gy - wy)) for gx, gy in got))
    return {
        "max_footprint_error_mm": round(fp_err, 6),
        "max_rotation_error_deg": round(rot_err, 6),
        "max_pad_error_mm": round(pad_err, 6),
        "missing": missing,
    }


def verify(cli: str, original: Path, candidate: Path, out_dir: Path,
           board: Board, state: State) -> Verification:
    before = kicad.run_drc(cli, original, out_dir / "drc_original.json")
    after = kicad.run_drc(cli, candidate, out_dir / "drc_candidate.json")
    added = compare_drc(before, after)
    rc = reload_check(cli, candidate, board, state)
    # IPC-D-356 has 0.0001 inch resolution, so pads can be off by ~2 um.
    reload_ok = not rc["missing"] and rc["max_pad_error_mm"] < 0.01 and rc["max_rotation_error_deg"] < 1e-3
    if added:
        reason = "candidate adds DRC errors: " + ", ".join(f"{t} +{n}" for t, n in added.items())
    elif not reload_ok:
        reason = f"candidate as written does not match the optimised placement: {rc}"
    else:
        reason = "no DRC errors added"
    return Verification(
        accepted=not added and reload_ok, reason=reason, drc_before=before, drc_after=after,
        added_errors=added, api_drc=api_drc(candidate), reload_check=rc,
    )
