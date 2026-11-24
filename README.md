# anvil-circuits

Electronics for anvil: KiCad round-trip, circuit simulation and
microcontroller emulation, as a separate service that the anvil CAD/physics
app talks to.

Status: being built (Phase 2, step 1 of 7). The plan, with every
measurement behind it, is `docs/PLAN.md`.

What works today:
- `anvil-circuits serve`: JSON-RPC on ws://127.0.0.1:7880 with `project.open`,
  `view.sheet` / `view.board` (KiCad SVG plus a hit-map with stable ids),
  `inspect`, `check.erc` / `check.drc`, and `doc.changed` notifications when
  KiCad saves.
- Our own `.kicad_pcb` reader agrees with pcbnew on all 17 KiCad 10 demo
  boards (9.3k pads, worst position error 6e-14 mm).

## Layout

| Path | What |
|---|---|
| `service/` | circuitsd (Python, uv): KiCad I/O, views, simulation, links to anvil |
| `backends/esp32/` | the ESP32 emulator host linked into lcgamboa's QEMU fork (GPL-2.0) |
| `scripts/tools.sh` | installs the pinned external tools (`scripts/tools.lock`) |
| `docs/` | plan, CRs to anvil's contract |
| `research/feasibility/` | Phase 1 probes |

## Install

```sh
ownbox install anvil-circuits     # full lifecycle: tools, venv, user unit
```

External tools go under `$ANVIL_CIRCUITS_HOME` (default
`~/.local/share/anvil-circuits`): KiCad 10.0.8 extracted from its official
AppImage (1.7 GB), ngspice 47 built from source, arduino-cli with the AVR core,
and optionally the ESP32 emulator (a 15-minute QEMU build).

## Why a separate project

anvil answers "what does this physical part do under load, heat or a
field". This project answers "what does this circuit and its firmware do".
They need different specialists, change for different reasons and fail
differently, so they are two projects joined by a narrow interface (chip
power out to anvil's heat solver, board geometry out to anvil's CAD).

## Limitations

- Schematics and boards are edited in KiCad; this service only views them.
- Simulation, the MCU runtime and the anvil link are not built yet (steps 2-6).
- See `docs/PLAN.md` section 8 for the full list.
