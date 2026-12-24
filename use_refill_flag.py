import pathlib, sys

kp = pathlib.Path("pcb_place/kicad.py")
vp = pathlib.Path("pcb_place/verify.py")
k = kp.read_text(encoding="utf-8")
v = vp.read_text(encoding="utf-8")

sig = "def run_drc(cli: str, board: Path, report_path: Path) -> DrcResult:\n"
out = '"--output", str(report_path), str(board)])'
drc = '    after = kicad.run_drc(cli, candidate, out_dir / "drc_candidate.json")\n'
counts = {"signature": k.count(sig), "output": k.count(out), "candidate drc": v.count(drc)}
if any(n != 1 for n in counts.values()):
    sys.exit(f"anchors {counts}, nothing written")

k = k.replace(sig, "def run_drc(cli: str, board: Path, report_path: Path, save: bool = False) -> DrcResult:\n")
k = k.replace(out, '"--refill-zones", *(["--save-board"] if save else []),\n                      ' + out)
v = v.replace("from . import kicad, zonefill\n", "from . import kicad\n")
v = v.replace("    zonefill.refill_zones(candidate, candidate)\n", "")
v = v.replace(drc, '    after = kicad.run_drc(cli, candidate, out_dir / "drc_candidate.json", save=True)\n')

kp.write_text(k, encoding="utf-8")
vp.write_text(v, encoding="utf-8")
for name in ("pcb_place/zonefill.py", "tests/test_zonefill.py"):
    pathlib.Path(name).unlink(missing_ok=True)
print("done: DRC now refills zones, candidate is saved refilled")
