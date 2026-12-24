"""Operations that need KiCad's own Python (pcbnew). Run as a script, never imported by pcb_place.

    <kicad-python> kicad_bridge.py <request.json>

pcbnew's SWIG bindings are deprecated and will be removed after KiCad 10,
so every use of them is kept in this one file.
"""
import json
import math
import sys

import pcbnew

COPPER = {"F.Cu": pcbnew.F_Cu, "B.Cu": pcbnew.B_Cu}


def mm(v):
    return pcbnew.ToMM(v)


def point(x, y):
    return pcbnew.VECTOR2I(int(round(x * 1e6)), int(round(y * 1e6)))


def pads(board):
    for fp in board.GetFootprints():
        for pad in fp.Pads():
            yield pad


def layers_of(item):
    return [name for name, layer in COPPER.items() if item.IsOnLayer(layer)]


def net_settings(board, item):
    try:
        nc = item.GetEffectiveNetClass()
        values = nc.GetTrackWidth(), nc.GetViaDiameter(), nc.GetViaDrill()
    except AttributeError:  # some KiCad versions return the net class as an opaque pointer
        ds = board.GetDesignSettings()
        values = ds.GetCurrentTrackWidth(), ds.GetCurrentViaSize(), ds.GetCurrentViaDrill()
    return dict(zip(("track", "via", "drill"), (mm(v) for v in values)))


def describe(board, wanted):
    """Position, net, layers and net class of the pads, tracks and vias with these uuids."""
    items = {}
    all_pads = list(pads(board))
    centre = {pad.m_Uuid.AsString(): fp.GetPosition()
              for fp in board.GetFootprints() for pad in fp.Pads()}
    for item in all_pads + list(board.GetTracks()):
        uuid = item.m_Uuid.AsString()
        if uuid not in wanted:
            continue
        is_pad = isinstance(item, pcbnew.PAD)
        pos = item.GetPosition()
        info = {"kind": "pad" if is_pad else "track", "net": item.GetNetname(),
                "x": mm(pos.x), "y": mm(pos.y), "layers": layers_of(item), **net_settings(board, item)}
        if is_pad:
            size = item.GetSize()
            info["narrow"] = mm(min(size.x, size.y))
            info["centre"] = [mm(centre[uuid].x), mm(centre[uuid].y)]
            near = []
            for other in all_pads:
                if other.GetNetname() != info["net"] or other.m_Uuid.AsString() == uuid:
                    continue
                q = other.GetPosition()
                d = math.hypot(mm(q.x) - info["x"], mm(q.y) - info["y"])
                if 0.01 < d <= 5.0:
                    near.append((d, mm(q.x), mm(q.y), layers_of(other)))
            info["neighbours"] = [{"x": x, "y": y, "layers": ly} for _, x, y, ly in sorted(near)[:3]]
        elif item.GetClass() == "PCB_TRACK":
            end = item.GetEnd()
            info["x2"], info["y2"] = mm(end.x), mm(end.y)
        items[uuid] = info
    return items


def apply(board, additions):
    for a in additions:
        net = board.FindNet(a["net"])
        if a["type"] == "via":
            via = pcbnew.PCB_VIA(board)
            via.SetPosition(point(*a["at"]))
            via.SetDrill(pcbnew.FromMM(a["drill"]))
            via.SetWidth(pcbnew.FromMM(a["size"]))
            via.SetNet(net)
            via.SetLocked(a.get("lock", False))
            board.Add(via)
        else:
            track = pcbnew.PCB_TRACK(board)
            track.SetStart(point(*a["start"]))
            track.SetEnd(point(*a["end"]))
            track.SetWidth(pcbnew.FromMM(a["width"]))
            track.SetLayer(COPPER[a["layer"]])
            track.SetNet(net)
            track.SetLocked(a.get("lock", False))
            board.Add(track)


def main():
    with open(sys.argv[1], encoding="utf-8") as f:
        req = json.load(f)
    board = pcbnew.LoadBoard(req["board"])
    op, out = req["op"], None
    if op == "export_dsn":
        ok = pcbnew.ExportSpecctraDSN(board, req["dsn"])
    elif op == "import_ses":
        ok = pcbnew.ImportSpecctraSES(board, req["ses"])
        if ok:
            pcbnew.SaveBoard(req["out"], board)
    elif op == "describe":
        out, ok = describe(board, set(req["uuids"])), True
    elif op == "apply":
        apply(board, req["additions"])
        pcbnew.SaveBoard(req["out"], board)
        ok = True
    else:
        raise SystemExit(f"unknown operation {op!r}")
    print("BRIDGE " + json.dumps({"ok": bool(ok), "result": out}))


if __name__ == "__main__":
    main()
