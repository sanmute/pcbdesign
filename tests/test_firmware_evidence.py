import copy
import json
import os
import re
import shutil
import struct
from pathlib import Path

import pytest

import run_firmware_evidence
from pcb_place.chip_profiles import DEFAULT_PROFILES_PATH, ProfileError, load_profile
from pcb_place.firmware_evidence import (EvidenceRulesError, block_scores, check_vector_table, compare, evaluate,
                                         load_evidence_rules)
from pcb_place.firmware_image import FirmwareError, load_firmware, to_ihex
from pcb_place.ghidra import GhidraError, check_raw, display_args, find_ghidra
from pcb_place.purpose_rules import load_rules

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "firmware_raw_fixture.json"
SAMPLE_BIN = ROOT / "sample.bin"
CONFIG = ROOT / "config.json"
COMPONENT_BLOCKS = [b.block for b in load_rules().blocks]


@pytest.fixture
def profile():
    return load_profile("stm32f103")


@pytest.fixture
def raw():
    return json.loads(FIXTURE.read_text())


def _write_profile(tmp_path, mutate):
    data = json.loads(DEFAULT_PROFILES_PATH.read_text())
    mutate(data["profiles"]["stm32f103"])
    path = tmp_path / "profiles.json"
    path.write_text(json.dumps(data))
    return path


def _firmware_with_vectors(n_bytes=512):
    words = [0x20005000, 0x08000041] + [0x08000045] * 5 + [0]
    data = bytearray(struct.pack("<8I", *words))
    data += bytes((i * 7 + 3) & 0xFF for i in range(n_bytes - len(data)))
    return bytes(data)


def _make_elf(data: bytes, paddr: int) -> bytes:
    ident = b"\x7fELF\x01\x01\x01" + bytes(9)
    header = struct.pack("<16sHHIIIIIHHHHHH", ident, 2, 40, 1, paddr | 1, 52, 0, 0x05000000, 52, 32, 1, 40, 0, 0)
    segment = struct.pack("<IIIIIIII", 1, 84, paddr, paddr, len(data), len(data), 5, 4)
    return header + segment + data


def _no_ghidra(monkeypatch):
    def fail(*a, **k):
        raise AssertionError("Ghidra must not be looked for or run for rejected input")
    monkeypatch.setattr(run_firmware_evidence, "find_ghidra", fail)
    monkeypatch.setattr(run_firmware_evidence, "run_ghidra", fail)


# ---------------------------------------------------------------- fixture JSON to flags (no Ghidra)


def test_fixture_json_gives_expected_flags_and_counts(raw):
    result = evaluate(raw, load_evidence_rules())
    fired = {f["flag"]: f for f in result["fired"]}
    assert [f["flag"] for f in result["fired"]] == [
        "names_sensor", "uses_usb", "names_display", "uses_i2c", "uses_usart", "names_usb", "uses_gpio"]
    assert {k: (v["count"], v["unit"]) for k, v in fired.items()} == {
        "names_sensor": (1, "strings"),
        "uses_usb": (1, "references"),
        "names_display": (1, "strings"),
        "uses_i2c": (3, "references"),
        "uses_usart": (3, "references"),
        "names_usb": (1, "strings"),
        "uses_gpio": (2, "references"),
    }
    assert {k: v["weight"] for k, v in fired.items()} == {
        "names_sensor": 3.0, "uses_usb": 2.0, "names_display": 2.0, "uses_i2c": 1.0,
        "uses_usart": 1.0, "names_usb": 1.0, "uses_gpio": 0.5}
    i2c = fired["uses_i2c"]["evidence"][0]
    assert i2c["peripheral"] == "I2C1" and i2c["references"] == 3
    assert i2c["sites"] == ["0x080000D0", "0x080000D4", "0x080000E0"]
    assert i2c["functions"] == ["i2c_init", "i2c_read"]
    sensor = fired["names_sensor"]["evidence"][0]
    assert (sensor["address"], sensor["string"], sensor["match"]) == ("0x08000100", "BME280 ready", "BME280")
    assert fired["names_sensor"]["strongest"] == '"BME280 ready" at 0x08000100 (referenced from 0x08000040)'
    assert fired["uses_usart"]["block"] is None

    not_fired = {n["flag"]: n["found"] for n in result["not_fired"]}
    assert not_fired == {"uses_adc": 0, "uses_pwm_timers": 0, "uses_spi": 0, "names_motor_driver": 0,
                         "names_wireless": 0, "names_gnss": 0, "names_battery": 0}


def test_pwm_flag_needs_pwm_registers_on_a_pwm_capable_timer(raw):
    rules = load_evidence_rules()
    assert "uses_pwm_timers" not in {f["flag"] for f in evaluate(raw, rules)["fired"]}
    raw["peripherals"]["TIM2"]["references"].append(
        {"from": "0x08000098", "to": "0x40000020", "register_offset": 32, "ref_type": "WRITE",
         "from_kind": "instruction", "function": "pwm_init"})
    fired = {f["flag"]: f for f in evaluate(raw, rules)["fired"]}
    assert fired["uses_pwm_timers"]["count"] == 1
    assert fired["uses_pwm_timers"]["evidence"][0]["peripheral"] == "TIM2"


def test_firmware_block_scores_stay_separate_from_component_ranking(raw):
    rules = load_evidence_rules()
    ranking = block_scores(evaluate(raw, rules)["fired"], rules)
    assert [(e["block"], e["score"]) for e in ranking] == [
        ("sensor_module", 4.0), ("usb_interface", 3.0), ("display", 2.0), ("mcu_control", 0.5)]
    purpose = {"ranking": [{"block": "motor_drive", "score": 9.0}, {"block": "mcu_control", "score": 2.0}]}
    before = copy.deepcopy(purpose)
    rows = {r["block"]: r for r in compare(ranking, purpose, COMPONENT_BLOCKS)}
    assert purpose == before
    assert rows["motor_drive"]["seen_in"] == "components only" and rows["motor_drive"]["firmware_score"] is None
    assert rows["mcu_control"]["seen_in"] == "both"
    assert (rows["mcu_control"]["component_score"], rows["mcu_control"]["firmware_score"]) == (2.0, 0.5)
    assert rows["display"]["seen_in"] == "firmware only"


def test_vector_table_check_catches_a_wrong_load_address(raw, profile):
    assert check_vector_table(raw, profile)["ok"]
    raw["vector_table"] = ["0x20005000", "0x00000041"] + raw["vector_table"][2:]
    result = check_vector_table(raw, profile)
    assert not result["ok"]
    assert any("reset handler 0x00000041 is NOT" in c for c in result["checks"])


# ---------------------------------------------------------------- chip profile


@pytest.mark.parametrize("field", ["processor", "load_base", "peripherals"])
def test_profile_missing_required_field_fails_clearly(tmp_path, field):
    path = _write_profile(tmp_path, lambda p: p.pop(field))
    with pytest.raises(ProfileError, match=f"chip profile 'stm32f103' .*missing required field '{field}'"):
        load_profile("stm32f103", path)


@pytest.mark.parametrize("mutate, message", [
    (lambda p: p["peripherals"].pop("USB"), "missing group USB"),
    (lambda p: p.update(load_base="flash"), "'flash' is not an address"),
    (lambda p: p.update(processor="Cortex-M3"), "Ghidra language ID"),
    (lambda p: p["peripherals"]["SPI"].update(SPI9="0x40013100"), "overlap"),
])
def test_malformed_profile_fails_clearly(tmp_path, mutate, message):
    with pytest.raises(ProfileError, match=message):
        load_profile("stm32f103", _write_profile(tmp_path, mutate))


def test_unknown_profile_name_lists_available():
    with pytest.raises(ProfileError, match="'nrf52' not found .*available: stm32f103"):
        load_profile("nrf52")


def test_stm32f103_profile_values(profile):
    assert profile.processor == "ARM:LE:32:Cortex" and profile.load_base == 0x08000000
    groups = {p.group for p in profile.peripherals}
    assert groups == {"GPIO", "USART", "I2C", "SPI", "TIM", "USB", "ADC"}
    usart1 = next(p for p in profile.peripherals if p.name == "USART1")
    assert usart1.base == 0x40013800 and usart1.size == 0x400


# ---------------------------------------------------------------- firmware input, rejected before Ghidra


def _rdp_hex(tmp_path):
    body = to_ihex(_firmware_with_vectors(), 0x08000000).replace(":00000001FF\n", "")
    path = tmp_path / "protected.hex"
    path.write_text(body + to_ihex(bytes([0x00, 0xFF]), 0x1FFFF800))
    return path


@pytest.mark.parametrize("name, content, message", [
    ("empty.bin", b"", "firmware file is empty"),
    ("blank.bin", b"\xff" * 4096, "only 0xFF bytes"),
    ("zeros.bin", b"\x00" * 4096, "only 0x00 bytes.*readout protection"),
    ("protected.hex", None, "read-protected: option bytes at 0x1FFFF800 set RDP = 0x00"),
])
def test_empty_or_read_protected_firmware_is_rejected_without_running_ghidra(
        tmp_path, monkeypatch, capsys, name, content, message):
    _no_ghidra(monkeypatch)
    monkeypatch.setenv("GHIDRA_INSTALL_DIR", str(tmp_path / "not-a-ghidra"))
    path = _rdp_hex(tmp_path) if content is None else tmp_path / name
    if content is not None:
        path.write_bytes(content)
    out = tmp_path / "out"
    code = run_firmware_evidence.main(["--firmware", str(path), "--profile", "stm32f103",
                                       "--config", str(CONFIG), "--out", str(out)])
    assert code == 2
    assert re.search(message, capsys.readouterr().err)
    assert not out.exists()


def test_hex_and_elf_load_to_the_same_image_as_bin(tmp_path, profile):
    data = SAMPLE_BIN.read_bytes()
    bin_image = load_firmware(SAMPLE_BIN, profile)
    hex_path = tmp_path / "sample.hex"
    hex_path.write_text(to_ihex(data, 0x08000000))
    elf_path = tmp_path / "sample.elf"
    elf_path.write_bytes(_make_elf(data, 0x08000000))
    for path, fmt in ((hex_path, "hex"), (elf_path, "elf")):
        image = load_firmware(path, profile)
        assert image.file_format == fmt
        assert image.data == bin_image.data and image.sha256 == bin_image.sha256


def test_hex_with_bad_checksum_is_rejected(tmp_path, profile):
    lines = to_ihex(_firmware_with_vectors(64), 0x08000000).splitlines()
    lines[1] = lines[1][:-2] + ("00" if lines[1][-2:] != "00" else "01")
    path = tmp_path / "bad.hex"
    path.write_text("\n".join(lines) + "\n")
    with pytest.raises(FirmwareError, match="line 2: checksum mismatch"):
        load_firmware(path, profile)


def test_missing_firmware_file_is_a_clear_error(tmp_path, profile):
    with pytest.raises(FirmwareError, match="firmware file not found"):
        load_firmware(tmp_path / "dump.bin", profile)


# ---------------------------------------------------------------- Ghidra discovery


def test_ghidra_install_dir_unset_is_a_clear_error():
    with pytest.raises(GhidraError, match="GHIDRA_INSTALL_DIR is not set"):
        find_ghidra({}, env={})


def test_ghidra_install_dir_that_is_not_ghidra_is_a_clear_error(tmp_path):
    with pytest.raises(GhidraError, match="is not a Ghidra install"):
        find_ghidra({}, env={"GHIDRA_INSTALL_DIR": str(tmp_path)})


def test_cli_without_ghidra_install_dir_exits_with_message(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GHIDRA_INSTALL_DIR", raising=False)
    code = run_firmware_evidence.main(["--firmware", str(SAMPLE_BIN), "--profile", "stm32f103",
                                       "--config", str(CONFIG), "--out", str(tmp_path / "out")])
    assert code == 2
    assert "GHIDRA_INSTALL_DIR is not set" in capsys.readouterr().err


def test_headless_arguments(profile):
    args = display_args(profile, 600)
    assert args[:2] == ["<temp project dir>", "pcb_place_fw"]
    pairs = {args[i]: args[i + 1] for i in range(2, len(args) - 1) if args[i].startswith("-")}
    assert pairs["-loader"] == "BinaryLoader"
    assert pairs["-loader-baseAddr"] == "0x08000000"
    assert pairs["-processor"] == "ARM:LE:32:Cortex"
    assert pairs["-preScript"] == "prepare_firmware.py" and pairs["-postScript"] == "export_evidence.py"
    assert args[-1] == "-deleteProject"


def test_raw_json_for_another_image_is_refused(raw, profile):
    image = load_firmware(SAMPLE_BIN, profile)
    with pytest.raises(GhidraError, match="made from a different image"):
        check_raw(raw, image)


# ---------------------------------------------------------------- rules file


@pytest.mark.parametrize("content, message", [
    ("not json", "is not valid JSON"),
    ('{"flags": [{"flag": "a", "kind": "string", "weight": 1, "block": null, "patterns": ["x"]}]}',
     'missing "rules_version"'),
    ('{"rules_version": "1", "flags": [{"flag": "a", "kind": "magic", "weight": 1, "block": null}]}',
     '"kind" must be one of'),
    ('{"rules_version": "1", "flags": [{"flag": "a", "kind": "string", "weight": 1, "patterns": ["x"]}]}',
     '"block" is required'),
    ('{"rules_version": "1", "flags": [{"flag": "a", "kind": "string", "weight": 1, "block": null, '
     '"patterns": ["("]}]}', "bad pattern"),
    ('{"rules_version": "1", "flags": [{"flag": "a", "kind": "peripheral", "weight": 1, "block": null}]}',
     '"groups" must be a non-empty list'),
])
def test_malformed_evidence_rules_fail_clearly(tmp_path, content, message):
    path = tmp_path / "rules.json"
    path.write_text(content)
    with pytest.raises(EvidenceRulesError, match=message):
        load_evidence_rules(path)


def test_missing_evidence_rules_file(tmp_path):
    with pytest.raises(EvidenceRulesError, match="evidence rule file not found"):
        load_evidence_rules(tmp_path / "nope.json")


# ---------------------------------------------------------------- determinism and the component outputs


def _cli_with_raw(tmp_path, out_name, purpose=None):
    firmware = tmp_path / "dump.bin"
    if not firmware.exists():
        firmware.write_bytes(_firmware_with_vectors())
    profile = load_profile("stm32f103")
    raw = json.loads(FIXTURE.read_text())
    raw["program"]["image_sha256"] = load_firmware(firmware, profile).sha256
    raw_path = tmp_path / "raw.json"
    raw_path.write_text(json.dumps(raw))
    args = ["--firmware", str(firmware), "--profile", "stm32f103", "--config", str(CONFIG),
            "--out", str(tmp_path / out_name), "--raw", str(raw_path)]
    if purpose is not None:
        args += ["--purpose", str(purpose)]
    assert run_firmware_evidence.main(args) == 0
    return tmp_path / out_name


def test_same_input_twice_gives_identical_output(tmp_path, monkeypatch):
    monkeypatch.delenv("GHIDRA_INSTALL_DIR", raising=False)
    a = _cli_with_raw(tmp_path, "a")
    b = _cli_with_raw(tmp_path, "b")
    for name in ("firmware_evidence.json", "firmware_evidence.md", "firmware_raw.json"):
        assert (a / name).read_bytes() == (b / name).read_bytes(), name
    doc = json.loads((a / "firmware_evidence.json").read_text())
    assert doc["ghidra"]["version"] == "12.2"
    assert doc["chip_profile"]["name"] == "stm32f103"
    assert [f["flag"] for f in doc["flags"]][:2] == ["names_sensor", "uses_usb"]
    assert doc["firmware_evidence"]["component_ranking_source"] is None


def test_purpose_json_is_read_but_not_changed(tmp_path, monkeypatch):
    monkeypatch.delenv("GHIDRA_INSTALL_DIR", raising=False)
    purpose = tmp_path / "purpose.json"
    purpose.write_text(json.dumps({"ranking": [{"block": "motor_drive", "score": 9.0}],
                                   "rules_version": "0.2.0", "input": {"source": "sample.net"}}))
    before = purpose.read_bytes()
    out = _cli_with_raw(tmp_path, "out", purpose=purpose)
    assert purpose.read_bytes() == before
    fe = json.loads((out / "firmware_evidence.json").read_text())["firmware_evidence"]
    assert fe["component_ranking_source"]["input"] == "sample.net"
    assert {r["block"]: r["seen_in"] for r in fe["comparison"]}["motor_drive"] == "components only"
    assert "firmware_evidence" in (out / "firmware_evidence.md").read_text()


# ---------------------------------------------------------------- sample firmware


def test_sample_bin_is_built_from_its_source(tmp_path):
    if shutil.which("clang") is None:
        pytest.skip("clang not installed")
    from tools.make_sample_firmware import main as build
    assert build(["--out", str(tmp_path / "sample.bin")]) == 0
    assert (tmp_path / "sample.bin").read_bytes() == SAMPLE_BIN.read_bytes()


# ---------------------------------------------------------------- Ghidra integration


@pytest.mark.skipif(not os.environ.get("GHIDRA_INSTALL_DIR"), reason="GHIDRA_INSTALL_DIR not set")
def test_ghidra_on_synthetic_firmware(tmp_path):
    outputs = []
    for run in ("first", "second"):
        out = tmp_path / run
        code = run_firmware_evidence.main(["--firmware", str(SAMPLE_BIN), "--profile", "stm32f103",
                                           "--config", str(CONFIG), "--out", str(out)])
        assert code == 0
        outputs.append(out)
    raw = json.loads((outputs[0] / "firmware_raw.json").read_text())
    assert raw["vector_table"][:2] == ["0x20005000", "0x08000131"]
    assert raw["program"]["function_count"] > 5
    assert raw["peripherals"]["I2C1"]["referencing_sites"] > 0
    assert raw["peripherals"]["SPI1"]["reference_count"] == 0
    doc = json.loads((outputs[0] / "firmware_evidence.json").read_text())
    assert doc["load_address_check"]["ok"]
    fired = {f["flag"] for f in doc["flags"]}
    assert {"names_sensor", "names_display", "uses_i2c", "uses_usart", "uses_pwm_timers", "uses_adc"} <= fired
    assert not fired & {"uses_usb", "uses_spi", "names_wireless"}
    for name in ("firmware_raw.json", "firmware_evidence.json", "firmware_evidence.md"):
        assert (outputs[0] / name).read_bytes() == (outputs[1] / name).read_bytes(), name
