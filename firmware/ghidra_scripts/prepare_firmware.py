# Ghidra pre-script for the pcb-place firmware evidence stage.
# @category pcb-place
# @runtime PyGhidra
#
# Runs before auto-analysis on a raw binary import. Argument: path to the
# parameters JSON written by pcb_place/ghidra.py.
#
# 1. Adds an uninitialized, volatile memory block for every peripheral in the
#    chip profile, so analysis creates references to peripheral registers
#    instead of dropping addresses that fall outside the flash image.
# 2. Marks the vector table: the first word is the initial stack pointer, and
#    every later word that is a Thumb address inside the image becomes an
#    entry point and a function, so analysis has code to start from.
import json

from ghidra.program.model.symbol import SourceType

params_path = list(getScriptArgs())[0]
with open(params_path) as f:
    params = json.load(f)

program = currentProgram
memory = program.getMemory()
symbols = program.getSymbolTable()

for p in params["peripherals"]:
    start = toAddr(p["base"])
    if memory.getBlock(start) is None:
        block = memory.createUninitializedBlock(p["name"], start, p["size"], False)
        block.setRead(True)
        block.setWrite(True)
        block.setExecute(False)
        block.setVolatile(True)
    symbols.createLabel(start, p["name"], SourceType.USER_DEFINED)

image_start = params["load_base"]
image_end = image_start + params["image_size"]
handlers = {}
for i in range(params["vector_table_words"]):
    address = image_start + 4 * i
    if address + 4 > image_end:
        break
    vector = toAddr(address)
    createDWord(vector)
    value = getInt(vector) & 0xFFFFFFFF
    if i == 0:
        symbols.createLabel(vector, "vector_initial_sp", SourceType.USER_DEFINED)
        continue
    target = value & ~1
    if value & 1 and image_start <= target < image_end:
        handlers.setdefault(target, i)

for target in sorted(handlers):
    address = toAddr(target)
    addEntryPoint(address)
    disassemble(address)
    name = "Reset_Handler" if handlers[target] == 1 else "vector_%d_handler" % handlers[target]
    if getFunctionAt(address) is None:
        createFunction(address, name)

print("prepare_firmware: %d peripheral blocks, %d vector handlers" % (len(params["peripherals"]), len(handlers)))
