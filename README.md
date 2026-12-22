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
