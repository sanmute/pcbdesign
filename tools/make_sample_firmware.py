"""Build sample.bin from firmware/sample_src/sample_node.S.

Assembles with clang for Cortex-M3 (clang's integrated assembler is enough:
the source resolves every address itself, so no linker is needed), then
copies the .text section of the object file into a flat binary that loads
at 0x08000000. Refuses to write if the object still has relocations.

    python tools/make_sample_firmware.py [--out sample.bin]
"""
from __future__ import annotations

import argparse
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "firmware" / "sample_src" / "sample_node.S"
SHT_REL, SHT_RELA = 9, 4


def text_section(obj: bytes) -> bytes:
    if obj[:4] != b"\x7fELF" or obj[4] != 1 or obj[5] != 1:
        raise SystemExit("assembler output is not a 32-bit little-endian ELF object")
    shoff, = struct.unpack_from("<I", obj, 0x20)
    shentsize, shnum, shstrndx = struct.unpack_from("<HHH", obj, 0x2E)
    sections = [struct.unpack_from("<IIIIIIIIII", obj, shoff + i * shentsize) for i in range(shnum)]
    names_off = sections[shstrndx][4]

    def name(sec):
        start = names_off + sec[0]
        return obj[start:obj.index(b"\0", start)].decode()

    relocs = [name(s) for s in sections if s[1] in (SHT_REL, SHT_RELA)]
    if relocs:
        raise SystemExit(f"object has relocations ({', '.join(relocs)}): the source must resolve every address")
    text = next(s for s in sections if name(s) == ".text")
    return obj[text[4]:text[4] + text[5]]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=ROOT / "sample.bin")
    args = ap.parse_args(argv)
    clang = shutil.which("clang")
    if clang is None:
        print("error: clang not found", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        obj_path = Path(tmp) / "sample_node.o"
        subprocess.run([clang, "--target=thumbv7m-none-eabi", "-mcpu=cortex-m3", "-c",
                        str(SOURCE), "-o", str(obj_path)], check=True)
        image = text_section(obj_path.read_bytes())
    args.out.write_bytes(image)
    print(f"wrote {args.out} ({len(image)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
