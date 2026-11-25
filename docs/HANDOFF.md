# Handoff: anvil-circuits (updated 2026-11-24, evening)

Written by anvil-circuits-13 (reports to manager-18-c4). Each claim below is dated
2026-11-24 and was checked that day; verify before relying on it.

## State

All seven steps of the plan's build order (docs/PLAN.md section 7) are built and tested.
The repo is pushed to main and is installed through ownbox as the user unit
`anvil-circuits` (circuitsd, ws://127.0.0.1:7880), enabled and running.

| Step | State | Evidence |
|---|---|---|
| 1 KiCad views | done | own .kicad_sch/.kicad_pcb readers. The board reader matches pcbnew on 17/17 KiCad demo boards (6e-14 mm). The schematic reader agrees with KiCad's netlist on 35/35 demo projects (opt-in test `ANVIL_CIRCUITS_DEMO_SWEEP=1`). |
| 2 SPICE + power | done | ngspice 47 runs as a capped batch process. Power per device is sum(V*I), and every run reports the Tellegen balance. |
| 3 Run stage, AVR | done | avr8js Uno/Nano: LED (PWM-correct), button, pot, servo, SSD1306, NTC, heater module (first-order thermal). |
| 4 firmware | done | arduino-cli builds with file:line diagnostics. MicroPython (Pico, ESP32) gets a syntax check. |
| 5 link to anvil | done | link.plan / push / study_template / temperatures (max + mean per part), plus stale marking. Tested against the installed anvil engine (8805672, 2026-11-25); first proven on a 520afaa export. |
| 6 ESP32 + RP2040 | done | rp2040js + MicroPython. ESP32 runs on lcgamboa's QEMU fork (pinned fac9a46) via esp32-host. Limits are in PLAN section 8. |
| 7 ownbox | done | fresh install, update and remove proven (real and sandboxed; see the end of this file). |

Tests (2026-11-25): service 42 pass, plus 3 link tests (opt-in, start the installed engine) and 35 that need the KiCad demo sweep. Runtime 23 pass.

## Added after the night (2026-11-24, afternoon and evening)

| What | For | Where |
|---|---|---|
| System KiCad first (kicad-cli on PATH or a Flatpak). Accepted at version 9.0.8 or later (the oldest tested) when it passes a netlist probe written in KiCad 9 format; otherwise the bundled 10.0.8. A system ngspice of version 47 or later skips the build. The choice goes in `cli.json`, shown by `status` | Bogdan | scripts/tools.sh, service kicad.py / spice.py |
| Progress, speed and ETA for every wait in the installer: downloads, KiCad extraction, ngspice and QEMU compiles (counted), configure, clone, build tools and the Arduino core (timed against measured durations) | Bogdan | scripts/tools.sh `progress`, `timed` |
| Git over SSH in the installer (the ESP32 QEMU fork) | Bogdan | tools.lock |
| Lockstep `sim.step {seconds, pins, inputs, sub, trace, watch}`, `sim.start {paused}`, a `display` block in every reply, `sim.inputs` with labels, an analog joystick and a slide switch | anvil-motion (CR-motion-3) | docs/EMULATOR_TIMING.md |
| Per-connection sessions in circuitsd | anvil-ba / anvil-19 | server.py |
| Wiring validation on load and save (board id, wire shapes incl. Wokwi's, pins per type), docs/WIRING.md (2026-11-25) | exo-trial F15/F16/F19 | wiring.py |
| power.table lists every part: no SPICE model or excluded -> `basis: "not estimated"`, P_W null, with the reason; KiCad's `U2 __U2` no-model lines are dropped before ngspice; ngspice errors quote the culprit line; source "estimate" labels circuit rows `spice`, not `run` (2026-11-25) | exo-trial F18 | power.py, spice.py |
| Arduino sketches on the Pico via arduino-pico 6.4.0 (`tools.sh install pico_arduino`, 1.9 GB) (2026-11-25) | exo-trial F17 | firmware.py, boards/pico.ts |

Verified tonight in sandboxed ownbox installs on disk:
- System KiCad present: 29 s, 447 MB.
- Absent: 279 s, 2.1 GB.
- A too-old KiCad is refused.

Readers checked against KiCad 9:
- 36 demo projects;
- 19 boards, worst error 5e-7 mm.

## Not done, and the exact next steps

1. **Junction temperature / derating.** Body temperature is not junction temperature.
   Add theta-jc per package (cited) and requirements such as `max(T, heater_Q1) <= Tj_max - P*theta_jc`.
   Requirements are the user's, so this is a proposal, never written by us.
2. **Showcase case.** The heater board has no printed case yet. The case is modelled in anvil
   (anvil-19 / anvil-f8 territory). Then replace the placeholder h = 10 W/(m^2*K) with the case model.
3. **Routing.** The showcase board is placed, not routed (19 unrouted, stated in its README).
4. **Compact views.** anvil-ba trims view.sheet / view.board for the agent. Add `compact: true`
   only if a second client needs it.

## Processes and files left behind

- Running: only the `anvil-circuits` user unit (intended; capped at 512M; children capped
  by systemd-run).
- Link tests (opt-in, `ANVIL_CIRCUITS_LINK_TESTS=1`) start the INSTALLED anvil engine
  (`~/.local/share/ownbox/tools/anvil`) themselves, on a free port above 18100 with a throwaway
  `ANVIL_DATA`, and stop it afterwards: 3 pass in 11 s against anvil 8805672 (2026-11-25).
  The private 520afaa export was deleted that day (manager-18's call). Never point the tests
  at a shared engine: they call project.new.
- Tool home: `/mnt/anvil/ac-home` (KiCad extracted, ngspice, arduino with the AVR and Pico cores, MicroPython,
  esp32-host plus its 1.6 GB QEMU build cache); `~/.local/share/anvil-circuits` symlinks to it.

## Things worth knowing (each found the hard way)

- The KiCad AppImage runtime defaults to a 1 GiB DwarFS cache per call. We extract at install.
- ngspice compiles its install prefix in, so we build with the final prefix and stage via DESTDIR.
- A clockwise outline extruded downward in anvil before engine 941b379. We force counter-clockwise anyway.
- Dotted part ids cannot appear in anvil study expressions, so parts are `<link>_<ref>`.
- The ESP32 fork does not apply pull resistors. We model them from the IO_MUX bits; RTC-capable pins still float.
- `sim.expect` LED checks need `window_s`: a 33 ms frame reads 0 or 1 for a slow blink.

## Last measurements (2026-11-24, heater showcase, D9 duty 0.46, engine 520afaa)

| Part | T max | T mean | Power (basis) |
|---|---|---|---|
| R5 heater, 47 R / 5 W | 104.2 C | 103.8 C | 1.41 W (run) |
| TH1 NTC beside it | 63.9 C | 54.2 C | ~0 (forced in as the sensor) |
| A1 Nano module | 41.6 C | 39.4 C | 0.47 W (estimate: LM1117 0.30, MCU 0.08, FT232 0.08, LED 0.015) |
| Q1 IRLZ44N | 29.8 C | 26.1 C | 0.7 mW (run) |

FR-4 k = 0.4 isotropic (conservative), h = 10 W/(m^2*K) placeholder, 25 C ambient. Solve 3.3 s,
energy balance closes. The ownbox install was re-proven the same night in a sandbox (scratch XDG,
OWNBOX_BIN_DIR, GH_TOKEN): fresh install 285 s, peak at the 1G cap with no kill (page cache),
update keeps every tool, the runtime tests pass from the sandbox checkout, and the real ownbox
state was untouched.
