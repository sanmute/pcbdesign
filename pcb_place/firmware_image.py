"""Read a firmware file (.bin, ELF or Intel HEX) into one flat image at the profile's load base.

The checks here run before Ghidra. A file that is empty, blank (only 0xFF or
only 0x00), or that carries option bytes enabling readout protection is
rejected with a clear message. Nothing here tries to get around readout
protection: a protected dump is refused, not repaired.
"""
from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass, field
from pathlib import Path

from .chip_profiles import ChipProfile, hexaddr

PT_LOAD = 1
EM_ARM = 40
FILL = 0xFF


class FirmwareError(ValueError):
    pass


@dataclass
class FirmwareImage:
    source: Path
    file_format: str
    file_sha256: str
    file_size: int
    base: int
    data: bytes
    notes: list[str] = field(default_factory=list)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


def detect_format(path: Path, raw: bytes) -> str:
    if raw[:4] == b"\x7fELF":
        return "elf"
    if path.suffix.lower() in (".hex", ".ihex", ".ihx") or raw.lstrip()[:1] == b":":
        return "hex"
    return "bin"


def parse_ihex(raw: bytes, name: str) -> dict[int, int]:
    """Intel HEX to {address: byte}. Record types 00, 01, 02, 04 are used; 03 and 05 (start address) are ignored."""
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        raise FirmwareError(f"{name}: not an Intel HEX file (non-ASCII bytes)") from None
    memory: dict[int, int] = {}
    upper = 0
    ended = False
    for lineno, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        if ended:
            raise FirmwareError(f"{name}, line {lineno}: data after the end-of-file record")
        if not line.startswith(":"):
            raise FirmwareError(f"{name}, line {lineno}: Intel HEX records start with ':'")
        try:
            rec = bytes.fromhex(line[1:])
        except ValueError:
            raise FirmwareError(f"{name}, line {lineno}: not hexadecimal") from None
        if len(rec) < 5 or len(rec) != rec[0] + 5:
            raise FirmwareError(f"{name}, line {lineno}: record length does not match its byte count")
        if sum(rec) & 0xFF:
            raise FirmwareError(f"{name}, line {lineno}: checksum mismatch")
        count, offset, rtype, payload = rec[0], (rec[1] << 8) | rec[2], rec[3], rec[4:-1]
        if rtype == 0x00:
            for i, b in enumerate(payload):
                memory[upper + offset + i] = b
        elif rtype == 0x01:
            ended = True
        elif rtype == 0x02 and count == 2:
            upper = ((payload[0] << 8) | payload[1]) << 4
        elif rtype == 0x04 and count == 2:
            upper = ((payload[0] << 8) | payload[1]) << 16
        elif rtype in (0x03, 0x05):
            continue
        else:
            raise FirmwareError(f"{name}, line {lineno}: unsupported record type {rtype:02X}")
    return memory


def parse_elf(raw: bytes, name: str) -> dict[int, int]:
    """Loadable segments of a 32-bit little-endian ARM ELF, at their load (physical) addresses."""
    if len(raw) < 52 or raw[4] != 1 or raw[5] != 1:
        raise FirmwareError(f"{name}: only 32-bit little-endian ELF files are supported")
    machine, = struct.unpack_from("<H", raw, 0x12)
    if machine != EM_ARM:
        raise FirmwareError(f"{name}: ELF machine {machine} is not ARM ({EM_ARM})")
    phoff, = struct.unpack_from("<I", raw, 0x1C)
    phentsize, phnum = struct.unpack_from("<HH", raw, 0x2A)
    if phnum == 0:
        raise FirmwareError(f"{name}: ELF has no program headers (an object file, not a linked image)")
    memory: dict[int, int] = {}
    for i in range(phnum):
        off = phoff + i * phentsize
        if off + 32 > len(raw):
            raise FirmwareError(f"{name}: program header {i} is past the end of the file")
        ptype, poffset, _vaddr, paddr, filesz, _memsz, _flags, _align = struct.unpack_from("<IIIIIIII", raw, off)
        if ptype != PT_LOAD or filesz == 0:
            continue
        if poffset + filesz > len(raw):
            raise FirmwareError(f"{name}: segment {i} is past the end of the file")
        for j, b in enumerate(raw[poffset:poffset + filesz]):
            memory[paddr + j] = b
    return memory


def _check_option_bytes(memory: dict[int, int], profile: ChipProfile, name: str) -> list[str]:
    rdp = profile.readout_protection
    if rdp is None or rdp.option_bytes_address not in memory:
        return []
    value = memory[rdp.option_bytes_address]
    if value != rdp.rdp_unprotected_value:
        raise FirmwareError(
            f"{name}: read-protected: option bytes at {hexaddr(rdp.option_bytes_address)} set RDP = 0x{value:02X} "
            f"(only 0x{rdp.rdp_unprotected_value:02X} means unprotected). A dump from a protected chip does not "
            "hold the firmware, and this tool does not try to get around readout protection.")
    return [f"option bytes present: RDP = 0x{value:02X} (unprotected)"]


def _flatten(memory: dict[int, int], profile: ChipProfile, name: str) -> tuple[bytes, list[str]]:
    notes = _check_option_bytes(memory, profile, name)
    end_limit = profile.load_base + profile.flash_size if profile.flash_size else 1 << 32
    flash = {a: b for a, b in memory.items() if profile.load_base <= a < end_limit}
    skipped = len(memory) - len(flash)
    if skipped:
        notes.append(f"{skipped} bytes outside flash ({hexaddr(profile.load_base)} onwards) were left out")
    if not flash:
        raise FirmwareError(f"{name}: no data in flash at {hexaddr(profile.load_base)}; "
                            f"check that the file matches profile {profile.name!r}")
    lowest, highest = min(flash), max(flash)
    if lowest != profile.load_base:
        notes.append(f"data starts at {hexaddr(lowest)}, not at the load base; the gap is filled with 0x{FILL:02X}")
    data = bytearray([FILL]) * (highest + 1 - profile.load_base)
    for a, b in flash.items():
        data[a - profile.load_base] = b
    gaps = len(data) - len(flash)
    if gaps and lowest == profile.load_base:
        notes.append(f"{gaps} bytes of gaps between segments filled with 0x{FILL:02X}")
    return bytes(data), notes


def _reject_blank(data: bytes, name: str) -> None:
    if not data:
        raise FirmwareError(f"{name}: firmware file is empty (0 bytes)")
    if data.count(0xFF) == len(data):
        raise FirmwareError(f"{name}: contains only 0xFF bytes, which is erased flash: the chip was blank "
                            "or the read did not return its contents")
    if data.count(0x00) == len(data):
        raise FirmwareError(f"{name}: contains only 0x00 bytes: an empty dump, or one read from a chip with "
                            "readout protection enabled. This tool does not try to get around readout protection.")


def load_firmware(path: str | Path, profile: ChipProfile) -> FirmwareImage:
    path = Path(path)
    if not path.is_file():
        raise FirmwareError(f"firmware file not found: {path}")
    raw = path.read_bytes()
    name = path.name
    if not raw:
        raise FirmwareError(f"{name}: firmware file is empty (0 bytes)")
    fmt = detect_format(path, raw)
    if fmt == "bin":
        data, notes = raw, [f"raw binary, loaded at {hexaddr(profile.load_base)} from the profile"]
        if profile.flash_size and len(raw) > profile.flash_size:
            raise FirmwareError(f"{name}: {len(raw)} bytes is larger than the profile's flash "
                                f"({profile.flash_size} bytes); is this a full-chip dump for another part?")
    else:
        memory = parse_elf(raw, name) if fmt == "elf" else parse_ihex(raw, name)
        if not memory:
            raise FirmwareError(f"{name}: firmware file is empty (no data records or loadable segments)")
        data, notes = _flatten(memory, profile, name)
    _reject_blank(data, name)
    return FirmwareImage(source=path, file_format=fmt, file_sha256=hashlib.sha256(raw).hexdigest(),
                         file_size=len(raw), base=profile.load_base, data=data, notes=notes)


def to_ihex(data: bytes, base: int) -> str:
    """Intel HEX text for data at base. Used by tests and handy for checking round trips."""
    lines = []
    upper = None
    for off in range(0, len(data), 16):
        addr = base + off
        if addr >> 16 != upper:
            upper = addr >> 16
            rec = bytes([2, 0, 0, 4, upper >> 8, upper & 0xFF])
            lines.append(":" + (rec + bytes([-sum(rec) & 0xFF])).hex().upper())
        chunk = data[off:off + 16]
        rec = bytes([len(chunk), (addr >> 8) & 0xFF, addr & 0xFF, 0]) + chunk
        lines.append(":" + (rec + bytes([-sum(rec) & 0xFF])).hex().upper())
    lines.append(":00000001FF")
    return "\n".join(lines) + "\n"
