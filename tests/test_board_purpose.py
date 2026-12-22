import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from board_purpose import classify


def top_block(result):
    return result["ranking"][0]["block"]


def blocks(result):
    return [entry["block"] for entry in result["ranking"]]


def test_motor_controller_board_ranks_motor_drive_first():
    board = {
        "components": [
            {"ref": "U1", "value": "STM32F103C8T6"},
            {"ref": "U2", "value": "DRV8833"},
            {"ref": "Y1", "value": "8MHz crystal"},
            {"ref": "J1", "value": "USB-C"},
        ]
    }
    result = classify(board)
    assert result["status"] == "ok"
    assert top_block(result) == "motor_drive"
    assert "mcu_control" in blocks(result)


def test_battery_charger_board_ranks_charging_first():
    board = {
        "components": [
            {"ref": "U1", "value": "TP4056"},
            {"ref": "BT1", "value": "18650 holder"},
            {"ref": "U2", "value": "AMS1117-3.3"},
        ]
    }
    result = classify(board)
    assert top_block(result) == "battery_charging"
    assert "power_supply" in blocks(result)


def test_sensor_node_ranks_sensor_module_first():
    board = {
        "components": [
            {"ref": "U1", "value": "ESP32-WROOM-32"},
            {"ref": "U2", "value": "BME280"},
            {"ref": "U3", "value": "MPU-6050"},
        ]
    }
    result = classify(board)
    assert top_block(result) == "sensor_module"
    assert "wireless_comm" in blocks(result)


def test_passives_only_board_is_unknown():
    board = {
        "components": [
            {"ref": "R1", "value": "10k"},
            {"ref": "C1", "value": "100nF"},
        ]
    }
    result = classify(board)
    assert result["status"] == "unknown"
    assert result["ranking"] == []


def test_matching_is_case_insensitive():
    board = {"components": [{"ref": "U1", "value": "tp4056"}]}
    result = classify(board)
    assert top_block(result) == "battery_charging"


def test_evidence_lists_the_matching_reference():
    board = {"components": [{"ref": "U9", "value": "DRV8825"}]}
    result = classify(board)
    assert result["ranking"][0]["evidence"] == ["U9: DRV8825"]


def test_shares_sum_to_one():
    board = {
        "components": [
            {"ref": "U1", "value": "ESP32"},
            {"ref": "U2", "value": "BME280"},
        ]
    }
    result = classify(board)
    total = sum(entry["share"] for entry in result["ranking"])
    assert abs(total - 1.0) < 0.01


def test_empty_board_does_not_crash():
    result = classify({"components": []})
    assert result["status"] == "unknown"
    assert result["component_count"] == 0
