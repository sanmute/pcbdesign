import json

from pcb_place.verify import _error_counts


def _report(tmp_path, violations):
    path = tmp_path / "drc.json"
    path.write_text(json.dumps({"violations": violations}), encoding="utf-8")
    return path


def _v(vtype, item_desc):
    return {"type": vtype, "severity": "error", "items": [{"description": item_desc}]}


def test_starved_thermal_counts_even_when_it_names_a_zone(tmp_path):
    path = _report(tmp_path, [_v("starved_thermal", "Zone [/GND] on F.Cu and B.Cu")])
    assert _error_counts(path) == ({"starved_thermal": 1}, 0)


def test_stale_fill_errors_naming_a_zone_are_excluded(tmp_path):
    path = _report(tmp_path, [_v("clearance", "Zone [/GND] on F.Cu"),
                              _v("courtyards_overlap", "Footprint U4")])
    assert _error_counts(path) == ({"courtyards_overlap": 1}, 1)
