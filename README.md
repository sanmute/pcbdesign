# pcb-place

Stage 1 of a KiCad placement optimizer. It reads an existing board, improves
component placement with simulated annealing, checks the result with KiCad
DRC, and writes a candidate board plus a report. It does not route.

```
python run_placement.py --board board.kicad_pcb --config config.json
```

Outputs go to `out/` (`--out` to change). The original board is never written.

| File | Contents |
|---|---|
| `out/board_candidate.kicad_pcb` | the board with new footprint positions |
| `out/report.json`, `out/report.md` | HPWL, moves accepted, DRC errors before/after, seed, parts moved > 10 mm |
| `out/drc_original.json`, `out/drc_candidate.json` | full kicad-cli DRC reports |
| `out/anneal.log` | the run log, objective every 500 iterations |

## Setup

Python 3.11+ and KiCad 8 or newer (tested with 10.0.9).

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest
```

kicad-cli is found through `"kicad_cli"` in config.json, `$KICAD_CLI`, `PATH`,
or the usual install folders (including `~/Applications/KiCad`). Tests that
need kicad-cli are skipped without it.

## Load route

1. **pcbnew**, if `import pcbnew` works in the running interpreter.
2. **kicad-cli fallback**: `pcb export pos` gives footprint position, rotation
   and side; `pcb export ipcd356` gives every pad's position and net.

Both routes take courtyards and the Edge.Cuts outline from the board's
S-expression, because neither export contains them.

On macOS, KiCad 10.0.9 ships pcbnew only for its bundled Python 3.9, so it
cannot be imported from Python 3.11+ and the kicad-cli route is used. The
pcbnew DRC call (`WriteDRCReport`) also crashes outside the KiCad GUI in that
build, so the API "second signal" is recorded as skipped in the report.

## How it works

- **Objective** (weights in config.json): total half-perimeter wirelength +
  courtyard overlap area + courtyard area outside the outline (shrunk by
  `edge_margin_mm`) + a thermal term that keeps `hot_parts` at least
  `hot_min_distance_mm` apart (edge to edge).
- **Annealing**: translate, rotate by 90°, or swap two parts with the same
  footprint. Seeded from config.json. The starting temperature is set
  automatically so about 80% of uphill moves are accepted at the start. Stops
  at `max_iterations`, or when the best objective has not improved for
  `stall_iterations`.
- **Fixed parts**: locked footprints, `fixed_parts`, and bottom-side parts.
- **Writing**: only moved footprints' `(at …)` change, plus the absolute
  angles of their pads and texts when they rotate. Tracks and vias on nets
  that touch a moved part are removed (`routing.remove_tracks_on_moved_nets`),
  because they no longer reach the pads.
- **Acceptance**: the candidate is accepted only if no DRC error type
  increases compared with the original, and if a kicad-cli re-export of the
  written file puts every pad where the optimizer intended.

## Approximations and limits

- Placement only. There is no routing, so unconnected items rise when traces
  are removed.
- Courtyards are treated as axis-aligned bounding boxes, which is exact for
  rectangular courtyards at multiples of 90°.
- Non-rectangular outlines use their bounding box as the placement area
  (reported as a warning).
- HPWL is computed from IPC-D-356 pad coordinates (0.0001 inch resolution).
- Bottom-side parts stay fixed. Silkscreen, zones and keep-outs are not part
  of the objective; zones are not refilled.
- `board.kicad_pcb` is a synthetic development board built with
  `tools/make_synthetic_board.py` (run with KiCad's bundled Python). Replace it
  with a real board to use the tool.

## Stage 3: board purpose classification

```
python run_purpose.py --netlist sample.net --config config.json
python run_purpose.py --board board.kicad_pcb --config config.json
```

Writes `out/purpose.json` (full result, input route, `rules_version`, rule
file hash) and `out/purpose.md` (summary and evidence table). It does not
touch the stage 1 outputs.

- **Input.** `--netlist` takes a KiCad `.net` (S-expression or XML) or the
  `{"components": [...]}` JSON of the old `board_purpose.py` prototype.
  `--board` tries, in order: `kicad-cli sch export netlist --format
  kicadsexpr` on the `.kicad_sch` next to the board; the footprint list
  through pcbnew; the footprint list in the `.kicad_pcb` itself. The route
  used, and why earlier routes were skipped, goes into the output.
- **Rules.** `purpose_rules.json` holds the blocks, their weights and regex
  patterns (case-insensitive, matched against value and footprint), and
  `rules_version`. `config.json` → `purpose` sets the rule file and the
  unknown threshold.
- **Scoring.** A block adds its weight once per component that matches it.
  Blocks are ranked by score, with ties in rule-file order. If the top score
  is below the threshold, status is `unknown`.
- **Samples.** `sample.net` (motor controller) and `samples/` (sensor node,
  passives only, battery charger as prototype JSON). The netlists are
  hand-written in KiCad 10's export format.

The rules are hand-written and untested on real boards. The output is a ranked
hypothesis.

## Firmware evidence (Ghidra)

Analyses a firmware image with Ghidra and reports which peripherals it drives
and which part names its strings mention. Results go in a separate
`firmware_evidence` section, next to the component ranking. They are not
added to the component scores. Only use firmware dumped from your own boards,
or from open-source projects you have the right to analyse.

### Setup

Ghidra 12.2 needs JDK 25 or newer. It runs Python scripts only through
PyGhidra, which needs its own Python environment. Ghidra's launcher creates
that environment in its user settings folder, and the commands below create
it from the wheels bundled with Ghidra, offline:

```
brew install openjdk
curl -LO https://github.com/NationalSecurityAgency/ghidra/releases/download/Ghidra_12.2_build/ghidra_12.2_PUBLIC_20261016.zip
shasum -a 256 ghidra_12.2_PUBLIC_20261016.zip
unzip -q ghidra_12.2_PUBLIC_20261016.zip -d ~/Applications
python3 -m venv ~/Library/ghidra/ghidra_12.2_PUBLIC/venv
~/Library/ghidra/ghidra_12.2_PUBLIC/venv/bin/python3 -m pip install --no-index -f ~/Applications/ghidra_12.2_PUBLIC/Ghidra/Features/PyGhidra/pypkg/dist pyghidra
export GHIDRA_INSTALL_DIR=~/Applications/ghidra_12.2_PUBLIC
```

The checksum should be
`2c2cd776db3c1f6a097ba418922378ac3649cadd5e844a6f5f088ae628a7be67`. If Ghidra
cannot find Java, set `JAVA_HOME=/opt/homebrew/opt/openjdk/libexec/openjdk.jdk/Contents/Home`
once. Ghidra remembers it. To use a different PyGhidra Python, set
`firmware.pyghidra_python` in `config.json`.

The project adds no new Python dependency. Ghidra, a JDK and PyGhidra are
external tools. clang is only needed to rebuild `sample.bin`.

### Run

```
python run_purpose.py --netlist sample.net --config config.json
python run_firmware_evidence.py --firmware sample.bin --profile stm32f103 --config config.json --out out/
```

The first command is optional. It writes `out/purpose.json`, which the second
command reads for its comparison table. The second command writes:

- `out/firmware_evidence.json`: the chip profile, the Ghidra version and
  analyzeHeadless arguments, a load address check, each fired flag with its
  weight and evidence (addresses with strings or peripheral names), the flags
  that did not fire, and the `firmware_evidence` section.
- `out/firmware_evidence.md`: a short summary of the top flags and the
  strongest evidence for each.
- `out/firmware_raw.json`: the JSON exported by the Ghidra script.
- `out/firmware_ghidra.log`: Ghidra's console output.

`--purpose PATH` compares against another component ranking. `--raw PATH`
reuses a `firmware_raw.json` for the same image instead of running Ghidra.

### How it works

- **Input.** The tool takes a raw `.bin`, an ELF file (its loadable segments)
  or an Intel HEX file, and flattens it to one image at the profile's load
  base. A file is rejected before Ghidra is looked for if:
  - it is empty;
  - it contains only 0xFF (erased flash);
  - it contains only 0x00 (an empty dump, or what a read-protected chip
    returns);
  - its option bytes enable readout protection (STM32F1: RDP byte other than
    0xA5).

  Nothing tries to get around readout protection.
- **Chip profile.** `firmware/chip_profiles.json` holds one profile,
  `stm32f103`: Ghidra processor `ARM:LE:32:Cortex`, flash at `0x08000000`,
  SRAM, and the 1 kB register blocks of GPIO, USART, I2C, SPI, TIM, USB and
  ADC from ST RM0008.
- **Ghidra.** `pcb_place/ghidra.py` starts `AnalyzeHeadless` the way
  `support/pyghidraRun -H` does. It imports the image with `-loader
  BinaryLoader -loader-baseAddr 0x08000000 -processor ARM:LE:32:Cortex` into a
  temporary project, which is deleted afterwards (also `-deleteProject`).
  - `firmware/ghidra_scripts/prepare_firmware.py` runs before analysis. It
    maps each peripheral as a volatile memory block, so references to
    registers are kept. It also marks the vector table handlers, so a raw
    binary has code to start from.
  - `firmware/ghidra_scripts/export_evidence.py` runs after analysis. It
    exports:
    - printable strings of at least 6 characters, with their addresses and
      referrers;
    - every reference into each peripheral, grouped and counted;
    - the first 8 vector table words.
- **Flags.** `firmware/evidence_rules.json` holds the flags, their weights and
  blocks. A flag fires at most once.
  - Peripheral flags count distinct referencing instructions.
    `uses_pwm_timers` only counts PWM setup registers on timers that can
    produce PWM.
  - String flags match part names such as BME280 or SSD1306.
  - UART and SPI point at no block, because each serves too many purposes.
- **Sample.** `sample.bin` is a synthetic image, not a dump. It is built from
  `firmware/sample_src/sample_node.S` by `tools/make_sample_firmware.py`. It
  drives USART1, I2C1 (BME280 and SSD1306), TIM3 PWM and ADC1, and uses no
  SPI or USB. `sample.net` describes a different synthetic board, so the
  comparison table in the sample output compares two unrelated designs.

### Limitations

- Only one chip profile (STM32F103).
- Peripheral matching is heuristic. It sees addresses Ghidra resolves to a
  peripheral block. It misses addresses computed at run time, such as a base
  plus a variable offset. A constant that happens to equal a peripheral
  address is counted by mistake.
- Ghidra's automatic analysis can miss or misread code. Check the evidence
  addresses in Ghidra before trusting a flag.
- Firmware evidence is not combined with the component score. That needs
  approval first.

## PCB component detector web app (pcb_app)

A local Flask page for the YOLO component detector trained in
`train_pcb_yolo.ipynb`. Upload a board photo and get back the photo with
boxes drawn on it, a table of detections and counts per class. It runs on
localhost only.

### Install and run

From the project folder:

```
python3 -m venv .venv
source .venv/bin/activate
pip install flask pillow ultralytics pyyaml
mkdir -p weights
```

Copy the trained model to `weights/best.pt`. The notebook's last cell saves
it to `MyDrive/pcb_yolo/runs/pcb_v1/best.pt` in Google Drive. Then start the
app:

```
flask --app pcb_app.app run --debug
```

Open http://127.0.0.1:5000. To use weights stored somewhere else, set
`PCB_WEIGHTS`:

```
PCB_WEIGHTS=/path/to/best.pt flask --app pcb_app.app run --debug
```

The JSON endpoint takes the same form fields as the upload page:

```
curl -F image=@board.jpg -F conf=0.25 http://127.0.0.1:5000/api/detect
```

### Dependencies

| Package | Why it is needed |
|---|---|
| Flask | Web server, routes, HTML templates and the test client used by pytest. |
| Pillow | Checks that an upload really is a JPEG or PNG, turns phone photos upright, and draws the boxes and labels. |
| ultralytics | Loads `best.pt` and runs YOLO inference. It installs PyTorch, which takes several hundred MB. The app needs it only to detect: the tests run without it. |
| PyYAML | Not used by the app. `merge_yolo.py` reads dataset `data.yaml` files with it, and ultralytics also depends on it. |

### Behaviour

- **Weights.** Loaded from `$PCB_WEIGHTS` (default `weights/best.pt`) on the
  first detection, not at startup, so the app starts without a model. If the
  weights or ultralytics are missing, the form shows a notice and detection
  returns a 503 naming what is missing.
- **Uploads.** JPEG or PNG only, checked by content rather than file name, at
  most 20 MB. Anything else gets a 400 explaining why. Files are saved in
  `uploads/` under random names, together with the annotated copy that
  `/results/<filename>` serves. Nothing deletes old uploads; clear the folder
  by hand.
- **Colours.** Each class has a fixed colour, so a resistor looks the same in
  every image.
- **No purpose classification.** `board_purpose.py` is not used. Its rules
  match part numbers such as STM32 or TP4056, which the detector never
  outputs: it only knows classes like `ic` or `capacitor`.

### Limitations

- Results are only as good as the model. The validation score in the notebook
  comes from public datasets and overstates accuracy on your own photos.
- The model sees each photo at 640 px on its longest side, the size it was
  trained at. Small parts such as 0402 passives in a full-board photo shrink
  to a few pixels and are often missed. Photograph part of the board, or
  move the camera closer.
- Detection runs on the CPU unless PyTorch finds a GPU, so the first request
  (model load) and large photos take a few seconds.
