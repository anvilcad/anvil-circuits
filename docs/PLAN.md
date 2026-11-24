# anvil-circuits: Phase 1 plan

This is the plan for anvil-circuits. It is a local service that knows what a circuit and its firmware do, and anvil's
electronics workspace is its client. Every number below was measured on
archserver on 2026-11-24, with the box loaded (another agent's 1.7 GiB solve
was running), unless it says otherwise. Scripts and raw outputs are in
`research/feasibility/`.

## 0. Summary

| Question | Answer | Basis |
|---|---|---|
| KiCad in user space | Yes. Use the official **KiCad 10.0.8 Lite AppImage** (302 MiB, one file). It runs directly; `kicad-cli` and headless `pcbnew` Python both work. | measured |
| KiCad round-trip | KiCad stays the editor. We read its files (`kicad-cli` + `pcbnew` + our own s-expr parse) and write only the files we own. | measured |
| Circuit simulation | ngspice 47 runs from user space. RC filter: f-3dB 141.03 Hz against 141.02 Hz analytic. Power per device works. | measured |
| MCU, AVR (Uno/Nano/Mega) | **avr8js** (MIT, the core Wokwi itself uses) runs a real Arduino blink at 2.7x realtime. simavr (GPL-3) is the same at 3.3x. | measured |
| MCU, ESP32 | Espressif's QEMU boots real firmware but **does not model GPIO**. lcgamboa's QEMU fork does model GPIO/ADC/I2C/SPI/LEDC through a callback API. | measured / see section 6.4 |
| MCU, RP2040 | rp2040js (MIT, Wokwi). | not measured yet |
| Wokwi itself | Not used. Its simulator is closed and cloud-run (50 free min/month CI, licence for VS Code). We use its MIT pieces (avr8js, rp2040js, wokwi-elements). | researched |
| Bridge to anvil | The circuits service is an ordinary client of the engine API. It writes board geometry as normal features and power as parameters. A small CR adds **link records** (origin, staleness). | contract read |

## 1. What the user does (UX)

The UX follows the workspace direction Bogdan gave (via manager-18-c4) and anvil-19's shell
plan (`anvil/app/docs/workspaces-plan.md`). The electronics workspace has five
stages, and the circuits service backs every one of them:

| Stage | v1 behaviour | Who edits |
|---|---|---|
| 1 Schematic | View, select and inspect. KiCad's SVG is the backdrop and our JSON hit-map sits over it (section 4.2). ERC markers. Clicking a part shows its value, SPICE model, power and pins. Buttons: "Open in KiCad", "Simulate" (DC/AC/transient plots). | KiCad (opened from the button). The service watches the files. |
| 2 Board | The same for the PCB: 2D layers SVG plus hit-map, a 3D preview (GLB), DRC markers, and a per-component power/temperature overlay once linked. | KiCad |
| 3 Firmware | File tree plus editor (Monaco), Build with a streamed log, errors with file:line. Arduino sketches via arduino-cli; MicroPython for ESP32/RP2040 as a no-compile option. | in-app |
| 4 Run | **The Wokwi-like stage.** A dev board plus parts (LED, button, pot, OLED, servo, sensors) on a canvas, wired by drag. Run, pause and reset; live LEDs, serial monitor, logic/scope view, and clicking buttons or turning pots changes the running firmware's inputs. | in-app: the **wiring diagram** is the one in-app editor in v1 |
| 5 Case | "Add to model" sends the board (outline plus component bodies) to the Model workspace as linked parts. The case is modelled there with anvil's normal tools. | anvil |

Two sources of truth, deliberately kept separate:

- **KiCad project** (`.kicad_sch`, `.kicad_pcb`): the real circuit, for anything that will be manufactured.
- **Wiring diagram** (`*.wiring.json`, shaped like Wokwi's `diagram.json`: parts, attrs, positions, connections): the quick breadboard prototype.
  "Export to KiCad" (v2) turns a wiring diagram into a starter schematic. v1 does not
  round-trip the other way: running a KiCad schematic's firmware means picking the
  MCU symbol and mapping its pins (section 6.5).

The agent: every stage is RPC ops, so Claude can write firmware, build it,
run it, assert on serial output and pin states, and read the power numbers. The
"Run" stage doubles as a test harness (`sim.expect`). That is the feedback loop
which lets an agent iterate on firmware without a person watching.

## 2. Architecture

```
 anvil app (Electron)                anvil-circuits service (this repo)
 ┌──────────────────────┐  JSON-RPC  ┌──────────────────────────────────────┐
 │ Electronics workspace│◄──────────►│ circuitsd  (Python, ws://127.0.0.1:  │
 │  stages 1-5, uses    │  ws :7880  │            7880)                     │
 │  wokwi-elements (MIT)│            │  project + file watch, KiCad I/O,    │
 └──────────────────────┘            │  ngspice (libngspice), power, links  │
          ▲                          │      │ stdio/ws          │ subprocess │
          │ JSON-RPC :7878           │  ┌───▼────────────┐  ┌───▼─────────┐  │
 ┌────────┴─────────┐   client of    │  │ board runtime  │  │ kicad worker│  │
 │ anvil engine     │◄───────────────┤  │ (Node): avr8js,│  │ (AppImage   │  │
 │ (unchanged, +CR) │  7878 (links)  │  │ rp2040js, parts│  │  python3.11 │  │
 └──────────────────┘                │  │ models, esp32  │  │  + pcbnew)  │  │
                                     │  │ via ↓          │  └─────────────┘  │
                                     │  │ esp32-host (C, │                   │
                                     │  │ libqemu, GPL)  │                   │
                                     │  └────────────────┘                   │
                                     └──────────────────────────────────────┘
```

- **circuitsd** (Python, uv) owns the state for electronics, the way the engine does for physics:
  the project's KiCad files, wiring diagrams, firmware, simulation results and links.
- **kicad worker**: a long-lived `python3.11` inside the KiCad AppImage with
  `pcbnew` imported. The import takes 3.6 s on the loaded box, so the worker is started once and
  never per call. `kicad-cli` handles exports (SVG, netlist, BOM, STEP/GLB, ERC/DRC).
  The worker is a fallback, because the SWIG `pcbnew` API is deprecated upstream in favour of the IPC API, and
  the IPC API needs a running GUI in KiCad 10. Our own `.kicad_sch`/`.kicad_pcb`
  s-expression reader is the primary path for hit-maps, which keeps us off a
  binding KiCad plans to remove.
- **board runtime** (Node/TypeScript): runs the MCU cores and the parts models in
  one process, so pin-level and I2C/SPI traffic never crosses a socket for AVR
  and RP2040. It pushes frames to circuitsd, and circuitsd forwards them to the app.
- **esp32-host** (C, links lcgamboa's `libqemu-xtensa.so`, GPL-2.0): a separate
  binary that registers pin, I2C, SPI, UART and LEDC callbacks and forwards events over a
  unix socket to the board runtime. Keeping it a separate process keeps the GPL on the
  emulator side of a process boundary, and keeps a QEMU crash from killing the
  runtime.
- **ngspice** as a batch process (`ngspice -b -r out.raw`) under a memory cap, with
  the binary rawfile parsed by us. *Changed in the build (2026-11-24):* the plan first
  said libngspice in-process; out of process a crash or a runaway transient cannot take
  circuitsd down and the cap is kernel-enforced. Cost: no streaming progress (a run
  replies at start and pushes `spice.done`, like anvil's `study.solve`).

Why two languages: KiCad's Python API is Python-only, and the open MCU cores
(avr8js, rp2040js) and the part visuals (wokwi-elements) are TypeScript. Each
half uses its ecosystem's own library rather than a port of it.

## 3. Install (ownbox, full lifecycle)

Everything lives under one data directory (`$AC_HOME`, default
`/mnt/anvil/ac-tools` on archserver, `~/.local/share/anvil-circuits` elsewhere),
and nothing goes on root or into system packages.

| Component | Source | Size on disk (measured) | Time |
|---|---|---|---|
| KiCad 10.0.8 Lite AppImage | kicad.org mirror, minisign-verified | 302 MiB | 29 s download |
| ngspice 47 (`libngspice.so` + code models) | Arch package extracted, or built from source (v2) | 7 MiB pkg | seconds |
| arduino-cli 1.6.0 + `arduino:avr` core | arduino.cc | 58 MiB + 386 MiB | 19 s |
| avr8js / rp2040js / wokwi-elements | npm | 624 KiB (avr8js) | 2 s |
| esp32-host + libqemu-xtensa (lcgamboa fork) | source build | see 6.4 | see 6.4 |
| ESP32 Arduino core (optional) | arduino-cli | not installed (estimated 2-3 GB) | |
| KiCad 3D models (optional) | per-model download on demand | full library is 3.2 GiB, so we fetch only what a board uses | |

- `install.setup`: fetches and verifies everything above, creates the venv and
  `node_modules`, writes a systemd user unit for circuitsd, and installs the launchers.
  An optional step asks about the ESP32 toolchain (multi-GB) on a TTY, and skips it under `--yes`.
- `install.update`: re-fetches versioned components only when their pinned
  version changes, migrates `*.wiring.json` and link records forward, and restarts the unit.
  User projects are never inside `$AC_HOME`.
- `install.remove`: stops and removes the unit and launchers. It asks before deleting `$AC_HOME`.

The extracted-Arch-package route also works (KiCad 10.0.8 plus 6 missing deps, 1.1 GiB with
libraries and demos). It is rejected because it links against whatever system
libraries are installed today, so the next `pacman -Syu` can break it silently.

## 4. Service API (JSON-RPC 2.0, ws://127.0.0.1:7880)

The conventions are the same as anvil's contract: units are strings, error `data.kind`, and
notifications are pushed. The list below is the v1 surface; field-level shapes go into this repo's
`docs/CONTRACT.md` when the build starts.

### 4.1 Project and files
| Method | Purpose |
|---|---|
| `project.open {dir}` / `project.get` | A circuits project = a directory with a KiCad project, `wiring/*.wiring.json`, `firmware/<name>/`, `sim/` results. |
| `kicad.open {file}` | Launch the KiCad GUI (AppImage) on the file. |
| notification `doc.changed {file, kind, changed: [refdes|net]}` | From the file watcher, after a KiCad save. Diffed against the last parse. |

### 4.2 Views (stages 1 and 2)
| Method | Purpose |
|---|---|
| `view.sheet {sheet}` → `{svg_url, hitmap}` | The KiCad-plotted SVG (cached by file hash) plus a hit-map in the same mm frame: `symbols[{id: refdes, bbox, pins[{num, name, net, xy}]}]`, `wires[{id, net, pts}]`, `labels`, `erc[{id, severity, msg, xy, refs}]`. KiCad's SVG has **no element ids** (measured: 18k paths, 2.9 MB per sheet), so it cannot be the pick layer by itself. |
| `view.board {layers}` → same shape | `footprints[{id, bbox, side, pads[{num, net, xy, shape}]}]`, `tracks[{id, net, layer, pts, width}]`, `zones`, `drc[...]`. |
| `view.board3d` → GLB url | `kicad-cli pcb export glb`, 1.8 s on a 63-footprint board |
| `inspect {id}` | Part details: value, footprint, SPICE model fields (`Sim.*`), last power, last temperature. |
| `check.erc` / `check.drc` | `kicad-cli` with JSON reports. |

### 4.3 Analog simulation
| Method | Purpose |
|---|---|
| `spice.run {analysis: op|dc|ac|tran, params, probes}` | Netlist from `kicad-cli sch export netlist --format spice`, nets renamed to safe ids, run in libngspice. Returns vectors, plus `power: {refdes: {avg_W, peak_W, window}}`. |
| notification `spice.progress` | |

**Power per device.** ngspice's `@R1[p]` works for resistors and sources, but `@D1[p]`
returned `inf` for a diode in transient (measured). The service therefore computes P
generically as sum over pins of V_pin times I_pin, from node voltages and
`savecurrents` terminal currents. This method gave finite, plausible diode power (2.18 µW
average in the rectifier demo). KiCad net names (`/rect_out`, `Net-_D1-A_`) break
ngspice expressions, so the netlist is rewritten to `n1..nN` with a name map. Both
gotchas were found in the measurements.

### 4.4 Firmware
| Method | Purpose |
|---|---|
| `fw.list` / `fw.read` / `fw.write` | Files under `firmware/<name>/`. |
| `fw.build {name, board}` → `{elf, hex, size}` | arduino-cli. Streams `fw.log`. Diagnostics are `{file, line, col, severity, msg}`. The blink build took 1.3 s. |

### 4.5 Run (stage 4)
| Method | Purpose |
|---|---|
| `wiring.get` / `wiring.op {op: part.add|part.move|part.delete|wire.add|wire.delete|attr.set}` / `wiring.undo` / `wiring.redo` | The one in-app editor. Undo is service-side. |
| `sim.start {wiring, firmware}` / `sim.pause` / `sim.reset` / `sim.speed {x}` | |
| `sim.input {part, control, value}` | Button down/up, pot 0..1, sensor value (temperature, distance, light). |
| notification `sim.frame` (≤ 30 Hz, diffs only) | `{t_sim, realtime_factor, leds: {id: brightness}, displays: {id: fb}, servos: {id: deg}, serial: "appended", pins?}`. LED brightness is the on-time fraction **over the frame**, so PWM dimming reads right instead of flickering at the frame rate. Display framebuffers are sent only when they change. `pins` are sent only while a logic/scope view is open. |
| `sim.expect {serial?: regex, pin?: {name, level, within}, timeout}` | A test assertion, for agents and CI. |
| `sim.trace {pins, window}` | VCD/PWL of pin waveforms (input to section 6.5). |

### 4.6 Board and links (stage 5)
| Method | Purpose |
|---|---|
| `board.export {}` | Outline polygon (mm), thickness, copper layer count and copper area fraction per layer; components as `{refdes, box: [w, d, h], at: [x, y, z], rot, side}`; optional STEP/GLB url. A board-only STEP takes 1.0 s, or 2.4 s with models. |
| `power.table {source: spice|run|estimate}` | `{refdes: {P_W, basis, window}}`. `basis` says whether the number came from SPICE, a firmware run, or a datasheet estimate. |
| `link.push {anvil_project}` / `link.pull_temperatures` | Section 5. |

## 5. Bridge to anvil (proposed CR, to go through manager-18-c4)

### 5.1 What needs no CR

The circuits service is an engine client, like the agent layer. Everything
below uses ops that already exist:

- **Board as a part.** `part.add {id: "<board>.pcb", material: "fr4-<board>"}` then
  `sketch` (a polygon from the outline, so cutouts are additional shapes) and `extrude`
  by the board thickness.
- **Components as parts.** One part per component that matters thermally
  (above a power threshold or user-picked; the rest are skipped, because 63 parts
  of mesh would blow the memory budget for nothing). Each is a `rect` sketch on the
  board face plus an `extrude` of the body height, and touches the board, so anvil's
  multi-part meshing gives perfect contact by default. A gap pad or thermal
  resistance becomes an `interfaces` contact with `h_c`.
- **Heat.** Each powered part gets a parameter `P_<ref>` ("0.42 W") via
  `param.set`. A study then writes `rho*cp*dt(T) = div(k*grad(T)) + P_U1/volume(U1)*inside(U1) + ...`.
  `inside(part)` and multi-part domains are already in the contract (sections 16 and 27).
- **Back-link.** `study.result` gives `mean(T)` or `max(T)` per component part. The
  circuits service reads it and shows temperature and derating in stage 2.
  Derating checks (for example "U1 Tj < 125 °C") use **requirements** (section 23.2), which
  the agent can write.
- **Materials.** An effective PCB conductivity is computed from the copper area
  fraction and layer count (in-plane k is much larger than through-plane k, so the board is anisotropic). v1 writes
  isotropic in-plane k and flags it; the anisotropic tensor waits until the engine
  takes tensor `k`. Body materials are epoxy mould compound and silicon, cited rows
  for the materials DB, written by its research agent.

### 5.2 CR-circuits-1: link records (needed)

Without this, generated parts are indistinguishable from hand-made ones and
nothing goes stale. The proposal:

```json
"links": [{
  "id": "blinky-board",
  "service": "anvil-circuits",
  "source": {"file": "electronics/blinky/blinky.kicad_pcb", "hash": "sha256:..."},
  "kind": "pcb",
  "parts": ["blinky.pcb", "blinky.U1", "blinky.D1"],
  "parameters": ["P_U1", "P_D1"],
  "power_basis": {"P_U1": "run:sim-0007 (estimate)", "P_D1": "spice:tran-0003"},
  "status": "fresh | stale | broken",
  "updated": "2026-11-24T02:30:00Z"
}]
```

- Parts and parameters owned by a link carry `"origin": {"link": id, "ref": "U1"}`.
  A hand edit to one is allowed but marks it `override`, and the layer badge shows it.
- `link.status` goes `stale` when the source hash changes (circuitsd tells the
  engine through `link.mark_stale`). Studies that read a stale link's parameters
  are themselves marked stale, using the existing study-staleness rule.
- `link.update {id}` is called by circuitsd only on the user's "Update". It is
  one history entry, and it is idempotent.
- New engine methods: `link.put`, `link.get`, `link.list`, `link.mark_stale`,
  `link.delete` (which removes the owned parts and parameters, and asks first in the UI).
- The `source` of a parameter value may be `anvil-circuits:<link>#<ref>`, which
  satisfies the "every constant is sourced" rule.

### 5.3 CR-circuits-2: STEP import (optional, v2)

`feature.add {op: "import", file: "x.step"}` so that real component models and
the board can appear for looks and enclosure fit. It is not needed for heat: boxes
mesh far better than detailed vendor STEP models, and it is boxes that go into the solve.

## 6. Measured feasibility (details)

### 6.1 KiCad
- Arch-extracted build: `kicad-cli version` = 10.0.8 in 0.33 s. AppImage: 0.47 s.
- On the `pic_programmer` demo (63 footprints, 376 tracks):
  - STEP board-only took 1.0 s (402 KB). STEP with models took 2.4 s; models were missing because the 3D library was not installed, and that was reported per file.
  - GLB took 1.8 s, the CSV position file 0.39 s and the BOM 0.43 s.
  - Schematic SVG took about 1 s for 2 sheets (3.9 MB).
- Headless `pcbnew` (SWIG) loads the board in 0.12 s from the Arch build and 0.36 s from the AppImage. It gives the outline polygon, 1.6 mm thickness, 2 copper layers, and per-footprint position, rotation, side, courtyard bbox, pads and 3D model paths.
  The import takes 0.38 s from the Arch build and 3.6 s from the AppImage on a loaded box.
- The SPICE netlist from the `rectifier` simulation demo runs unchanged in ngspice. KiCad 10 symbols carry `Sim.Device`, `Sim.Pins`, `Sim.Params` and `Sim.Type`.
- Gotchas:
  - The installed `spinit` hardcodes `/usr/lib/ngspice` codemodel paths, so we rewrite them.
  - KiCad looks for `/usr/share/kicad/schemas/api.v1.schema.json`. A missing copy is a harmless warning.
  - Position CSV Y is negated relative to pcbnew coordinates, because KiCad's Y axis points down.

### 6.2 ngspice 47
| Test | Result | Check |
|---|---|---|
| RC low-pass, R=1k, C=1µ, load 10k: DC op | Vout 4.5455 V, P(R1) 0.2066 mW, P(RL) 2.066 mW | hand calculation: 5·10/11 = 4.5455 V, 0.4545²/1k = 0.2066 mW, 4.5455²/10k = 2.066 mW |
| AC f-3dB (absolute -3 dB) | 141.03 Hz | Thevenin R = 909.1 Ω, fc = 175.07 Hz, DC gain -0.83 dB → 141.02 Hz |
| Transient 20 ms, 10 µs steps | 2053 points, average powers, 35 ms total | |
| Rectifier diode power | `@d1[p]` = inf; V·I method = 2.18 µW average | method switched as described in 4.3 |

### 6.3 AVR (Arduino Uno), same `blink.ino` (D13 at 500 ms, plus Serial)
| Core | Licence | Result | Speed | Size |
|---|---|---|---|---|
| simavr (git 13d4ed3) | GPL-3.0 | PB5 edges at 0.500145, 1.000195, ... s; UART "on"/"off" | 3.3x realtime | 5 s build |
| avr8js 0.21.1 | MIT | identical edge times; UART "on"/"off" | 2.7x realtime | 624 KiB |
| Renode 1.17.1 | MIT | Zephyr shell on its Uno **R4** (RA4M1) model; it has **no AVR, ESP32 or RP2040** boards | 2 s virtual in 2.3 s host, plus 6 s startup | 204 MiB |
| qemu-system-avr (upstream) | GPL-2.0 | not run: only USART and the 16-bit timer are modelled (docs) | | |

Choice: **avr8js** in the Node runtime. It is fast enough, permissively licensed, the same
core Wokwi uses (so its peripheral behaviour has been tested by millions of
Wokwi runs), and it lives next to rp2040js and the parts models. simavr stays as a
cross-check oracle in tests: the two cores must agree on edge times.

### 6.4 ESP32
- Espressif QEMU `esp-develop-9.2.2-20261109` (149 MiB with the riscv32 build, covering ESP32, S3, C3, C6, H2 and P4)
  boots MicroPython 1.29.0 to the REPL in 3.0 s, and `sleep_ms(1000)` measures 1006 ms.
- But `Pin(2).value(1)` reads back 0 (no GPIO model), and touching the ADC rebooted
  the chip. This is consistent with Espressif's docs: UART and Ethernet only, no GPIO matrix, no I2C.
- **lcgamboa's QEMU fork** (branch `picsimlab-esp32`, last commit 2026-11-22; used by PICSimLab and
  Velxio) adds GPIO, ADC, LEDC PWM, RMT, I2C and SPI for ESP32, ESP32-C3 and S3, exposed as C callbacks
  (`qemu_picsimlab_register_callbacks`: write_pin, dir_pin, i2c_event, spi_event,
  uart_tx, rmt; plus `set_pin` and `set_apin` for inputs). The host must embed it as
  `libqemu-xtensa.so`.
- Build result (2026-11-24, commit `fac9a46`): xtensa-only build, 920 s at -j2 on a loaded
  box, peak 736 MiB (cgroup memory.peak). QEMU's objects are -fPIE, so a shared
  `libqemu-xtensa.so` fails to link (TPOFF32 relocations); instead our host's `main()` is
  linked into the QEMU executable in place of `system/main.c` (`esp32-host`, 64 MiB). With
  the same MicroPython 1.29.0 image on machine `esp32-picsimlab`:
  - REPL in 7.2 s (loaded box; 3.0 s on Espressif's build).
  - `Pin(2)` toggled every 250 ms: the host callback saw edges at 9.034, 9.288, 9.538 s,
    and the pin reads back what was written. **GPIO works.**
  - `ADC(Pin(34)).read()` returns 0 (the value the host had set) instead of rebooting.
  - `PWM(Pin(4), freq=1000)` reports 998 Hz; MicroPython reads back duty 0. The host
    reads LEDC duty from `qemu_picsimlab_get_internals` instead (to verify in step 6).
  - Bit-banged I2C on GPIO21/22 arrives at the host as pin edges (scan finds nothing, as
    expected with no device attached). Hardware I2C arrives as `i2c_event` transactions.
  Recipe: `research/feasibility/esp32/BUILD.md`.

Wi-Fi: none of the open emulators has real Wi-Fi. Espressif's emulator has an
OpenCores Ethernet NIC, and Velxio reports SLIRP NAT with fixed SSIDs on the lcgamboa
fork (not verified here). v1 says "no Wi-Fi" plainly.

### 6.5 Mixed signal (firmware plus analog)
- v1, one-way: run the firmware, record pin waveforms (`sim.trace`), then run ngspice with the MCU pins
  as PWL sources (with a series R_out from the datasheet). This covers PWM into an RC
  filter, an LED with its resistor, and a MOSFET gate drive. It cannot cover firmware that reads back
  an analog result it caused, a closed loop.
- v2, closed loop: ngspice's XSPICE `d_cosim` (ngspice 42 and later) loads a shared library
  into the analog timestep loop. Wrapping the AVR core in a `d_cosim` model gives a true
  co-simulation. No open project does KiCad + MCU emulator + ngspice today (researched).
- Wokwi itself is digital-only with idealised parts, so v1 already matches it, and v2 goes past it.

### 6.6 MCU power (for the heat link)
No emulator models power. The estimate is: current per mode from the datasheet
(active at f_clk, idle, sleep), times the time in each mode as counted by the runtime
(sleep instructions and idle loops), plus pin source currents from the parts models
(for an LED, (Vcc - Vf)/R), times Vcc. It is tagged `basis: estimate`, which the UI and
the link record show. It is a screen for "will this regulator cook", not a verdict.

## 7. Build order (each step ends runnable and tested)

1. **circuitsd skeleton + KiCad views**: project open, file watch, s-expr parser,
   `view.sheet` and `view.board` hit-maps, `check.erc` and `check.drc`. Tests on the KiCad demos.
2. **spice.run + power table**: libngspice binding, net renaming, V·I power, analytic tests
   (RC, divider, diode).
3. **Board runtime, AVR**: avr8js plus parts (LED, button, pot, servo, SSD1306 over TWI,
   DHT22, HC-SR04, NTC), `wiring.*`, `sim.*`, `sim.expect`. Cross-checked against simavr.
4. **fw.build** with arduino-cli; MicroPython path.
5. **Link to anvil** (built 2026-11-24 against engine 76c6516): `link.plan` (dry run),
   `link.push` (link.put + link.update, one history entry, idempotent), `link.study_template`,
   `link.temperatures`, and stale marking on a KiCad save. End-to-end test on the heater
   showcase against a private engine: board + 4 parts, solve 4 s, energy balance closes.
   Measured at duty 0.46: R5 104 C mean, the NTC beside it 54 C, the Nano 39 C, the MOSFET
   26 C (FR-4 k = 0.4 isotropic, h = 10 W/(m^2*K) placeholder). v1 reports MEAN temperature
   per part: max over a part is not available in study equations yet (asked of the engine).
6. **ESP32** via esp32-host (lcgamboa), then **RP2040** via rp2040js.
7. ownbox manifest exercised: fresh install, update on a populated install.

## 8. Limitations (known now)

- KiCad editing happens in KiCad. The app views; it does not edit schematics or boards in v1.
- Parts are idealised and digital in the Run stage, the same as Wokwi. Analog behaviour comes from ngspice
  in a separate run (one-way in v1).
- MCU power is an estimate from datasheet modes, not a measurement.
- No Wi-Fi or Bluetooth emulation in any open emulator we found.
- ESP32 (measured 2026-11-24 on the pinned fork): GPIO, ADC1, hardware I2C writes and
  UART work. I2C reads return 0xFF (v1 ESP32 parts are write-only, e.g. the SSD1306),
  LEDC PWM duty is not reported, there is no SPI part. Internal pull resistors are
  modelled from the IO_MUX bits with about 10 ms lag; on RTC-capable pins (0, 2, 4,
  12-15, 25-27, 32-39) ESP-IDF sets pulls through RTC_IO registers the fork does not
  expose, so a pulled-up input there floats low. The ESP32 runs in real time in QEMU and
  cannot be stepped or sped up like the AVR and RP2040 cores.
- Pico: the board drawing is ours to make; wokwi-elements has no Pico (Wokwi's board
  drawings are in wokwi-boards, which has no licence).
- ESP32 depends on a one-person QEMU fork (lcgamboa, pinned at `fac9a46`, 2026-11-22), behind
  the MCU-backend interface so a replacement stays local. As of 2026-11-24 no other open
  emulator models ESP32 GPIO. If the fork stalls, ESP32 GPIO stalls with it.
- The `pcbnew` SWIG API is deprecated upstream, and our own s-expr parser is the hedge. KiCad
  11's headless IPC server (unverified) may replace both.
- Component 3D models are fetched per board on demand. The full library (3.2 GiB) is not installed.
- Board conductivity is isotropic in v1, though real PCBs are strongly anisotropic. This is flagged.
- simavr, QEMU and lcgamboa's fork are GPL. They run as separate processes. We
  do not copy Velxio code (AGPL).
