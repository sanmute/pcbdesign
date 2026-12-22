import json
from pathlib import Path

import pytest

from pcb_place.netlist import NetlistError, components_from_board, read_netlist_file
from pcb_place.purpose import classify
from pcb_place.purpose_rules import RulesError, load_rules
from run_purpose import main

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "sample.net"
PASSIVES = ROOT / "samples" / "passives_only.net"
PROTOTYPE_BLOCKS = ["power_supply", "battery_charging", "mcu_control", "motor_drive",
                    "wireless_comm", "gnss", "sensor_module", "usb_interface"]


def _classify_file(path, **kw):
    return classify({"components": read_netlist_file(path).components}, **kw)


# ---------------------------------------------------------------- required


def test_kicad_netlist_with_motor_driver_mcu_and_crystal_ranks_motor_drive_first():
    comps = read_netlist_file(SAMPLE).components
    values = {c["ref"]: c["value"] for c in comps}
    assert values["U1"] == "STM32F103C8T6" and values["U2"].startswith("DRV8833") and values["Y1"] == "8MHz"
    result = classify({"components": comps})
    assert result["status"] == "ok"
    assert result["ranking"][0]["block"] == "motor_drive"
    mcu = next(e for e in result["ranking"] if e["block"] == "mcu_control")
    assert "Y1: 8MHz" in mcu["evidence"] and "U1: STM32F103C8T6" in mcu["evidence"]


def test_passives_only_netlist_is_unknown_with_empty_ranking():
    result = _classify_file(PASSIVES)
    assert result["status"] == "unknown"
    assert result["ranking"] == []
    assert result["component_count"] == 5
    assert result["top_two_summary"] == "No functional block matched (status unknown)."


def test_missing_rule_file_raises_clear_error(tmp_path):
    with pytest.raises(RulesError, match="rule file not found: .*nope.json"):
        load_rules(tmp_path / "nope.json")


@pytest.mark.parametrize("content, message", [
    ("not json", "is not valid JSON"),
    ('{"blocks": [{"block": "a", "weight": 1, "patterns": ["x"]}]}', 'missing "rules_version"'),
    ('{"rules_version": "1", "blocks": []}', '"blocks" must be a non-empty list'),
    ('{"rules_version": "1", "blocks": [{"block": "a", "weight": 1, "patterns": ["("]}]}', "bad pattern"),
    ('{"rules_version": "1", "blocks": [{"block": "a", "weight": 0, "patterns": ["x"]}]}', "positive number"),
    ('{"rules_version": "1", "blocks": [{"block": "a", "weight": 1, "patterns": ["x"]},'
     ' {"block": "a", "weight": 1, "patterns": ["y"]}]}', "defined twice"),
])
def test_malformed_rule_file_raises_clear_error(tmp_path, content, message):
    p = tmp_path / "rules.json"
    p.write_text(content)
    with pytest.raises(RulesError, match=message):
        load_rules(p)


def test_cli_reports_unknown_rule_file(tmp_path, capsys):
    code = main(["--netlist", str(SAMPLE), "--config", str(ROOT / "config.json"),
                 "--rules", str(tmp_path / "missing.json"), "--out", str(tmp_path / "out")])
    assert code == 2
    assert "rule file not found" in capsys.readouterr().err
    assert not (tmp_path / "out" / "purpose.json").exists()


def test_same_input_gives_identical_output(tmp_path):
    comps = read_netlist_file(SAMPLE).components
    assert classify({"components": comps}) == classify({"components": comps})
    outs = []
    for name in ("a", "b"):
        out = tmp_path / name
        assert main(["--netlist", str(SAMPLE), "--config", str(ROOT / "config.json"), "--out", str(out)]) == 0
        outs.append(out)
    for f in ("purpose.json", "purpose.md"):
        assert (outs[0] / f).read_bytes() == (outs[1] / f).read_bytes()


# ---------------------------------------------------------------- rules


def test_rule_file_keeps_prototype_blocks_and_mcu_weight():
    rules = load_rules()
    assert [b.block for b in rules.blocks] == PROTOTYPE_BLOCKS
    weights = {b.block: b.weight for b in rules.blocks}
    assert weights["mcu_control"] == 1.0
    assert rules.version


def test_output_carries_rules_version_and_threshold():
    result = _classify_file(SAMPLE)
    assert result["rules_version"] == load_rules().version
    assert result["threshold"] == 2.0


# ---------------------------------------------------------------- scoring


def test_each_block_counts_once_per_component():
    result = classify({"components": [{"ref": "U1", "value": "DRV8825 motor driver", "footprint": "TMC2209"}]})
    assert result["ranking"] == [{"block": "motor_drive", "score": 3.0, "share": 1.0,
                                  "evidence": ["U1: DRV8825 motor driver"]}]


def test_one_component_can_support_two_blocks():
    result = classify({"components": [{"ref": "U1", "value": "ESP32-WROOM-32"}]})
    assert {e["block"]: e["score"] for e in result["ranking"]} == {"wireless_comm": 3.0, "mcu_control": 1.0}


def test_footprint_text_is_matched():
    result = classify({"components": [{"ref": "J1", "value": "HOST",
                                       "footprint": "Connector_USB:USB_A_Molex_67643_Horizontal"}]})
    assert result["ranking"][0]["block"] == "usb_interface"
    assert result["ranking"][0]["evidence"] == ["J1: HOST"]


def test_ties_follow_rule_file_order_not_component_order():
    comps = [{"ref": "U1", "value": "CH340G"}, {"ref": "U2", "value": "AMS1117"}]
    a = classify({"components": comps})
    b = classify({"components": list(reversed(comps))})
    assert [e["block"] for e in a["ranking"]] == [e["block"] for e in b["ranking"]] \
        == ["power_supply", "usb_interface"]


def test_status_unknown_below_threshold_keeps_ranking():
    result = classify({"components": [{"ref": "Y1", "value": "16MHz"}]})
    assert result["status"] == "unknown"
    assert [e["block"] for e in result["ranking"]] == ["mcu_control"]
    assert "below threshold 2" in result["top_two_summary"]


def test_threshold_comes_from_config(tmp_path):
    cfg = json.loads((ROOT / "config.json").read_text())
    cfg["purpose"]["unknown_threshold"] = 50.0
    cfg["purpose"]["rules_file"] = str(ROOT / "purpose_rules.json")
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(cfg))
    assert main(["--netlist", str(SAMPLE), "--config", str(cfg_path), "--out", str(tmp_path / "o")]) == 0
    doc = json.loads((tmp_path / "o" / "purpose.json").read_text())
    assert doc["status"] == "unknown" and doc["threshold"] == 50.0


def test_top_two_summary_names_two_highest_blocks():
    s = _classify_file(SAMPLE)["top_two_summary"]
    assert s.startswith("Top blocks: motor_drive (score 9, 69%) then power_supply")


# ---------------------------------------------------------------- input


def test_xml_netlist_matches_sexpr_netlist(tmp_path):
    xml = tmp_path / "s.net"
    xml.write_text("""<?xml version="1.0" encoding="UTF-8"?>
<export version="E"><components>
  <comp ref="U2"><value>DRV8833PWP</value><footprint>Package_SO:HTSSOP-16</footprint>
    <libsource lib="Driver_Motor" part="DRV8833PWP" description="Dual H-bridge"/></comp>
  <comp ref="Y1"><value>8MHz</value><footprint>Crystal:Crystal_SMD_3225-4Pin_3.2x2.5mm</footprint></comp>
</components></export>""")
    cl = read_netlist_file(xml)
    assert cl.route == "KiCad netlist file (XML)"
    assert [c["ref"] for c in cl.components] == ["U2", "Y1"]
    assert cl.components[0]["description"] == "Dual H-bridge"


def test_prototype_json_file_is_accepted():
    cl = read_netlist_file(ROOT / "samples" / "battery_charger.json")
    assert cl.route == "prototype JSON file"
    assert classify({"components": cl.components})["ranking"][0]["block"] == "battery_charging"


def test_netlist_value_is_the_component_value_not_a_property_value():
    comps = read_netlist_file(SAMPLE).components
    assert all(c["value"] != "Root" for c in comps)


@pytest.mark.parametrize("content, message", [
    ('{"parts": []}', '"components" list'),
    ("(kicad_pcb (version 1))", "expected \\(export"),
    ("hello", "unrecognised format"),
])
def test_bad_netlist_raises_clear_error(tmp_path, content, message):
    p = tmp_path / "x.net"
    p.write_text(content)
    with pytest.raises(NetlistError, match=message):
        read_netlist_file(p)


def test_board_without_schematic_falls_back_and_reports_route(tmp_path, monkeypatch):
    import pcb_place.netlist as netlist_mod

    def no_pcbnew(board):
        raise ImportError("no pcbnew in test")

    monkeypatch.setattr(netlist_mod, "_pcbnew_components", no_pcbnew)
    cl = components_from_board(ROOT / "board.kicad_pcb", {}, tmp_path)
    assert cl.route == "board file footprint list (.kicad_pcb)"
    assert any("no board.kicad_sch" in n for n in cl.notes)
    assert any("pcbnew" in n for n in cl.notes)
    assert {c["ref"] for c in cl.components} >= {"U1", "U2", "J1"}
    assert next(c for c in cl.components if c["ref"] == "U2")["value"] == "LDO"
