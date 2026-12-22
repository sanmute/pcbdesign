"""Generate the synthetic development board (board.kicad_pcb).

Run with KiCad's bundled Python, which is the only interpreter that can import
pcbnew on this machine:

    ~/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3 \
        tools/make_synthetic_board.py board.kicad_pcb

The board is deliberately badly placed (parts scattered far from what they
connect to) and partly routed, so the optimizer has work to do and the DRC
comparison sees real copper.
"""
import os
import sys

import pcbnew

FP_ROOT = os.path.join(
    os.path.dirname(pcbnew.__file__),
    "..", "..", "..", "..", "..", "..", "..", "SharedSupport", "footprints",
)
FP_ROOT = os.environ.get("KICAD_FOOTPRINT_DIR", os.path.normpath(FP_ROOT))

# ref, library, footprint, value, x, y, rotation, locked
PARTS = [
    ("J1", "Connector_PinHeader_2.54mm", "PinHeader_1x04_P2.54mm_Vertical", "CONN", 5.0, 20.0, 0, True),
    ("U1", "Package_SO", "SOIC-8_3.9x4.9mm_P1.27mm", "MCU", 48.0, 30.0, 0, False),
    ("U2", "Package_TO_SOT_SMD", "SOT-23-5", "LDO", 50.0, 8.0, 0, False),
    ("Q1", "Package_TO_SOT_SMD", "SOT-23", "NMOS", 20.0, 34.0, 90, False),
    ("D1", "LED_SMD", "LED_0603_1608Metric", "LED", 12.0, 6.0, 0, False),
    ("R1", "Resistor_SMD", "R_0603_1608Metric", "10k", 30.0, 6.0, 0, False),
    ("R2", "Resistor_SMD", "R_0603_1608Metric", "10k", 15.0, 28.0, 90, False),
    ("R3", "Resistor_SMD", "R_0603_1608Metric", "1k", 54.0, 20.0, 0, False),
    ("R4", "Resistor_SMD", "R_0603_1608Metric", "330", 35.0, 34.0, 0, False),
    ("C1", "Capacitor_SMD", "C_0603_1608Metric", "100n", 25.0, 15.0, 0, False),
    ("C2", "Capacitor_SMD", "C_0603_1608Metric", "1u", 10.0, 35.0, 0, False),
    ("C3", "Capacitor_SMD", "C_0603_1608Metric", "1u", 40.0, 22.0, 270, False),
    ("C4", "Capacitor_SMD", "C_0603_1608Metric", "100n", 30.0, 26.0, 0, False),
]

# net -> list of (ref, pad number)
NETS = {
    "VIN": [("J1", "1"), ("U2", "1"), ("U2", "3"), ("C2", "1")],
    "GND": [("J1", "2"), ("U2", "2"), ("C2", "2"), ("C3", "2"), ("C1", "2"),
            ("U1", "4"), ("Q1", "2"), ("C4", "2")],
    "+3V3": [("U2", "5"), ("C3", "1"), ("U1", "8"), ("C1", "1"), ("R1", "1"), ("R2", "1")],
    "SCL": [("J1", "3"), ("U1", "5"), ("R1", "2")],
    "SDA": [("J1", "4"), ("U1", "6"), ("R2", "2")],
    "LED_K": [("D1", "1"), ("Q1", "3")],
    "LED_A": [("D1", "2"), ("R4", "2")],
    "GATE": [("U1", "3"), ("R3", "1")],
    "GATE_R": [("R3", "2"), ("Q1", "1")],
    "LED_PWR": [("R4", "1"), ("C4", "1"), ("U1", "7")],
}


def mm(v):
    return pcbnew.FromMM(v)


def main(out_path):
    board = pcbnew.BOARD()

    rect = pcbnew.PCB_SHAPE(board)
    rect.SetShape(pcbnew.SHAPE_T_RECT)
    rect.SetLayer(pcbnew.Edge_Cuts)
    rect.SetStart(pcbnew.VECTOR2I(mm(0), mm(0)))
    rect.SetEnd(pcbnew.VECTOR2I(mm(60), mm(40)))
    rect.SetWidth(mm(0.05))
    board.Add(rect)

    footprints = {}
    for ref, lib, name, value, x, y, rot, locked in PARTS:
        fp = pcbnew.FootprintLoad(os.path.join(FP_ROOT, lib + ".pretty"), name)
        if fp is None:
            raise SystemExit("footprint not found: %s:%s" % (lib, name))
        fp.SetReference(ref)
        fp.SetValue(value)
        fp.SetPosition(pcbnew.VECTOR2I(mm(x), mm(y)))
        fp.SetOrientationDegrees(rot)
        fp.SetLocked(locked)
        board.Add(fp)
        footprints[ref] = fp

    nets = {}
    for code, net_name in enumerate(NETS, start=1):
        net = pcbnew.NETINFO_ITEM(board, net_name, code)
        board.Add(net)
        nets[net_name] = net
        for ref, pad_num in NETS[net_name]:
            pad = footprints[ref].FindPadByNumber(pad_num)
            if pad is None:
                raise SystemExit("pad not found: %s.%s" % (ref, pad_num))
            pad.SetNet(net)

    # Partial routing: explicit polylines that run around other pads.
    def track(net_name, a, via_points, b, width=0.25):
        pa = footprints[a[0]].FindPadByNumber(a[1]).GetPosition()
        pb = footprints[b[0]].FindPadByNumber(b[1]).GetPosition()
        pts = [pa] + [pcbnew.VECTOR2I(mm(x), mm(y)) for x, y in via_points] + [pb]
        for s, e in zip(pts, pts[1:]):
            t = pcbnew.PCB_TRACK(board)
            t.SetStart(s)
            t.SetEnd(e)
            t.SetWidth(mm(width))
            t.SetLayer(pcbnew.F_Cu)
            t.SetNet(nets[net_name])
            board.Add(t)

    track("VIN", ("U2", "1"), [(47.0, 7.05), (47.0, 8.95)], ("U2", "3"))
    track("GATE", ("U1", "3"), [(44.0, 30.635), (44.0, 20.0)], ("R3", "1"))
    track("+3V3", ("U2", "5"), [(51.1375, 4.0), (40.0, 4.0)], ("C3", "1"))

    pcbnew.SaveBoard(out_path, board)
    print("wrote", out_path)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "board.kicad_pcb")
