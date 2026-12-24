from pcb_place.kicad import parse_ipcd356


def _rec(code, net, ref, pin, access, x, y):
    line = [" "] * 60
    for start, text in ((0, code), (3, net), (20, ref), (27, pin), (39, access)):
        line[start:start + len(text)] = text
    line[41:] = list(f"X{x:06d}Y{y:06d}")
    return "".join(line)


def test_via_records_are_skipped():
    text = "\n".join([
        _rec("317", "GND", "R1", "1", "01", 1000, 2000),
        _rec("317", "GND", "VIA", "", "01", 3000, 4000),
    ])
    rows = parse_ipcd356(text)
    assert [r.ref for r in rows] == ["R1"]
