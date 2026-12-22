"""Load and validate firmware/chip_profiles.json, one profile per chip family."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PROFILES_PATH = Path(__file__).resolve().parent.parent / "firmware" / "chip_profiles.json"
REQUIRED_FIELDS = ("processor", "load_base", "peripherals")
REQUIRED_GROUPS = ("GPIO", "USART", "I2C", "SPI", "TIM", "USB", "ADC")
DEFAULT_PERIPHERAL_SIZE = 0x400
DEFAULT_VECTOR_WORDS = 16


class ProfileError(ValueError):
    pass


@dataclass(frozen=True)
class Peripheral:
    group: str
    name: str
    base: int
    size: int

    def contains(self, address: int) -> bool:
        return self.base <= address < self.base + self.size


@dataclass(frozen=True)
class ReadoutProtection:
    option_bytes_address: int
    rdp_unprotected_value: int


@dataclass(frozen=True)
class ChipProfile:
    name: str
    description: str
    processor: str
    load_base: int
    flash_size: int | None
    sram_base: int | None
    sram_size: int | None
    vector_table_words: int
    peripherals: tuple[Peripheral, ...]
    readout_protection: ReadoutProtection | None
    source: Path
    sha256: str

    def summary(self) -> dict:
        """JSON form for reports: addresses as hex strings, as in the profile file."""
        groups: dict[str, dict[str, str]] = {}
        for p in self.peripherals:
            groups.setdefault(p.group, {})[p.name] = hexaddr(p.base)
        return {
            "name": self.name,
            "description": self.description,
            "processor": self.processor,
            "load_base": hexaddr(self.load_base),
            "flash_size_bytes": self.flash_size,
            "sram": None if self.sram_base is None else {"base": hexaddr(self.sram_base), "size_bytes": self.sram_size},
            "vector_table_words": self.vector_table_words,
            "peripheral_size_bytes": self.peripherals[0].size,
            "peripherals": groups,
            "file_sha256": self.sha256,
        }


def hexaddr(value: int) -> str:
    return f"0x{value:08X}"


def _addr(value, where: str) -> int:
    if isinstance(value, bool):
        raise ProfileError(f"{where}: must be an address such as \"0x08000000\"")
    if isinstance(value, int):
        n = value
    elif isinstance(value, str):
        try:
            n = int(value, 0)
        except ValueError:
            raise ProfileError(f"{where}: {value!r} is not an address such as \"0x08000000\"") from None
    else:
        raise ProfileError(f"{where}: must be an address such as \"0x08000000\"")
    if not 0 <= n <= 0xFFFFFFFF:
        raise ProfileError(f"{where}: {value!r} is outside the 32-bit address space")
    return n


def _size(value, where: str) -> int:
    n = _addr(value, where)
    if n <= 0:
        raise ProfileError(f"{where}: must be greater than zero")
    return n


def load_profile(name: str, path: str | Path | None = None) -> ChipProfile:
    path = Path(path) if path is not None else DEFAULT_PROFILES_PATH
    if not path.is_file():
        raise ProfileError(f"chip profile file not found: {path}")
    raw = path.read_bytes()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ProfileError(f"chip profile file {path.name} is not valid JSON: {e}") from None
    profiles = data.get("profiles") if isinstance(data, dict) else None
    if not isinstance(profiles, dict) or not profiles:
        raise ProfileError(f"chip profile file {path.name}: \"profiles\" must be a non-empty object")
    if name not in profiles:
        raise ProfileError(f"chip profile {name!r} not found in {path.name}; available: {', '.join(sorted(profiles))}")
    entry = profiles[name]
    where = f"chip profile {name!r} ({path.name})"
    if not isinstance(entry, dict):
        raise ProfileError(f"{where}: must be an object")

    missing = [f for f in REQUIRED_FIELDS if f not in entry]
    if missing:
        raise ProfileError(f"{where}: missing required field{'s' if len(missing) > 1 else ''} "
                           f"{', '.join(repr(m) for m in missing)}; required: {', '.join(REQUIRED_FIELDS)}")

    processor = entry["processor"]
    if not isinstance(processor, str) or processor.count(":") != 3:
        raise ProfileError(f"{where}: \"processor\" must be a Ghidra language ID such as \"ARM:LE:32:Cortex\"")
    load_base = _addr(entry["load_base"], f"{where}, load_base")
    flash_size = _size(entry["flash_size"], f"{where}, flash_size") if "flash_size" in entry else None

    sram_base = sram_size = None
    if "sram" in entry:
        sram = entry["sram"]
        if not isinstance(sram, dict) or "base" not in sram or "size" not in sram:
            raise ProfileError(f"{where}: \"sram\" must be an object with \"base\" and \"size\"")
        sram_base = _addr(sram["base"], f"{where}, sram.base")
        sram_size = _size(sram["size"], f"{where}, sram.size")

    vector_words = entry.get("vector_table_words", DEFAULT_VECTOR_WORDS)
    if isinstance(vector_words, bool) or not isinstance(vector_words, int) or vector_words < 8:
        raise ProfileError(f"{where}: \"vector_table_words\" must be an integer of at least 8")
    psize = _size(entry.get("peripheral_size", DEFAULT_PERIPHERAL_SIZE), f"{where}, peripheral_size")

    groups = entry["peripherals"]
    if not isinstance(groups, dict):
        raise ProfileError(f"{where}: \"peripherals\" must be an object of groups")
    missing_groups = [g for g in REQUIRED_GROUPS if g not in groups]
    if missing_groups:
        raise ProfileError(f"{where}: \"peripherals\" is missing group{'s' if len(missing_groups) > 1 else ''} "
                           f"{', '.join(missing_groups)}; required: {', '.join(REQUIRED_GROUPS)}")
    peripherals: list[Peripheral] = []
    for group, members in groups.items():
        if not isinstance(members, dict) or not members:
            raise ProfileError(f"{where}: peripherals.{group} must be a non-empty object of name: base address")
        for pname, base in members.items():
            peripherals.append(Peripheral(group, pname, _addr(base, f"{where}, peripherals.{group}.{pname}"), psize))
    peripherals.sort(key=lambda p: p.base)
    for a, b in zip(peripherals, peripherals[1:]):
        if b.base < a.base + a.size:
            raise ProfileError(f"{where}: peripherals {a.name} and {b.name} overlap "
                               f"({hexaddr(a.base)} + {a.size} bytes reaches {hexaddr(b.base)})")
    names = [p.name for p in peripherals]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise ProfileError(f"{where}: peripheral names used twice: {', '.join(dupes)}")

    rdp = None
    if "readout_protection" in entry:
        r = entry["readout_protection"]
        if not isinstance(r, dict) or "option_bytes_address" not in r or "rdp_unprotected_value" not in r:
            raise ProfileError(f"{where}: \"readout_protection\" needs \"option_bytes_address\" and "
                               "\"rdp_unprotected_value\"")
        rdp = ReadoutProtection(_addr(r["option_bytes_address"], f"{where}, readout_protection"),
                                _addr(r["rdp_unprotected_value"], f"{where}, readout_protection") & 0xFF)

    return ChipProfile(
        name=name,
        description=str(entry.get("description", "")),
        processor=processor,
        load_base=load_base,
        flash_size=flash_size,
        sram_base=sram_base,
        sram_size=sram_size,
        vector_table_words=vector_words,
        peripherals=tuple(peripherals),
        readout_protection=rdp,
        source=path,
        sha256=hashlib.sha256(raw).hexdigest(),
    )
