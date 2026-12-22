# Ghidra post-script for the pcb-place firmware evidence stage.
# @category pcb-place
# @runtime PyGhidra
#
# Runs after auto-analysis. Argument: path to the parameters JSON written by
# pcb_place/ghidra.py; the output path is in it. Writes JSON with:
#   strings          printable ASCII runs of at least min_string_length
#                    characters in the image, with address and the code or
#                    data locations that reference them
#   peripherals      every reference into each profile peripheral's address
#                    range, grouped by peripheral name and counted
#   vector_table     the first 8 words at the load base, to check the load
#                    address (word 0 is the initial stack pointer, word 1 the
#                    reset handler)
# Lists are sorted by address and the file has no timestamps or paths, so the
# same image gives the same file.
import json
import re

from ghidra.framework import Application
from ghidra.program.model.address import AddressSet

params_path = list(getScriptArgs())[0]
with open(params_path) as f:
    params = json.load(f)

program = currentProgram
memory = program.getMemory()
listing = program.getListing()
refs = program.getReferenceManager()
functions = program.getFunctionManager()
MAX_REFERRERS = 20


def hexaddr(address):
    return "0x%08X" % address.getOffset()


def function_name(address):
    func = functions.getFunctionContaining(address)
    return None if func is None else func.getName()


def block_bytes(block):
    size = int(block.getSize())
    buf = bytearray(size)
    pos = 0
    chunk = 65536
    while pos < size:
        n = min(chunk, size - pos)
        data = getBytes(block.getStart().add(pos), n)
        buf[pos:pos + n] = bytes(b & 0xFF for b in data)
        pos += n
    return bytes(buf)


strings = []
string_re = re.compile(rb"[\x20-\x7e\t]{%d,}" % params["min_string_length"])
for block in memory.getBlocks():
    if not block.isInitialized():
        continue
    data = block_bytes(block)
    for m in string_re.finditer(data):
        address = block.getStart().add(m.start())
        referrers = sorted(r.getFromAddress().getOffset() for r in refs.getReferencesTo(address))
        strings.append({
            "address": hexaddr(address),
            "text": m.group().decode("ascii"),
            "null_terminated": m.end() < len(data) and data[m.end()] == 0,
            "reference_count": len(referrers),
            "referenced_from": ["0x%08X" % a for a in referrers[:MAX_REFERRERS]],
        })

peripherals = {}
for p in params["peripherals"]:
    start = toAddr(p["base"])
    found = []
    for dest in refs.getReferenceDestinationIterator(AddressSet(start, start.add(p["size"] - 1)), True):
        for r in refs.getReferencesTo(dest):
            source = r.getFromAddress()
            found.append({
                "from": hexaddr(source),
                "to": hexaddr(dest),
                "register_offset": int(dest.subtract(start)),
                "ref_type": str(r.getReferenceType()),
                "from_kind": "instruction" if listing.getInstructionAt(source) is not None else "data",
                "function": function_name(source),
            })
    found.sort(key=lambda e: (e["from"], e["to"], e["ref_type"]))
    peripherals[p["name"]] = {
        "group": p["group"],
        "base": "0x%08X" % p["base"],
        "reference_count": len(found),
        "referencing_sites": len(set(e["from"] for e in found)),
        "references": found,
    }

base = toAddr(params["load_base"])
vector_table = []
for i in range(8):
    address = base.add(4 * i)
    if not memory.contains(address.add(3)):
        break
    vector_table.append("0x%08X" % (getInt(address) & 0xFFFFFFFF))

result = {
    "format": "pcb-place firmware_raw",
    "format_version": 1,
    "ghidra_version": str(Application.getApplicationVersion()),
    "program": {
        "name": program.getName(),
        "language_id": str(program.getLanguageID()),
        "compiler_spec": str(program.getCompilerSpec().getCompilerSpecID()),
        "image_base": "0x%08X" % params["load_base"],
        "image_size_bytes": params["image_size"],
        "image_sha256": params["image_sha256"],
        "instruction_count": int(listing.getNumInstructions()),
        "function_count": int(functions.getFunctionCount()),
    },
    "min_string_length": params["min_string_length"],
    "strings": strings,
    "peripherals": peripherals,
    "vector_table": vector_table,
}
with open(params["output"], "w") as f:
    json.dump(result, f, indent=2, sort_keys=True)
    f.write("\n")
print("export_evidence: %d strings, %d peripheral references" % (
    len(strings), sum(v["reference_count"] for v in peripherals.values())))
