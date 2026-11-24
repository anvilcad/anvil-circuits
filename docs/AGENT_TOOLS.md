# Agent tools for anvil-circuits

This is the tool set anvil's ask agent (anvil-ba, `anvil/agent` MCP server) uses to work
with electronics. Each tool is a thin wrapper over circuitsd's JSON-RPC on
`ws://127.0.0.1:7880`. The client sends `circuits.hello {client: "agent"}`.

The rules are the same as the engine's (anvil CONTRACT sections 11 and 23.2):

- **Tools are read-only.** Running a simulation, building firmware into the
  project's `.anvil-circuits/build/` directory and opening a project change no user
  source, so they are tools.
- **Edits are proposals.** Writing firmware, changing a wiring diagram or updating a
  link is something the agent proposes and the user accepts. A new proposal kind,
  `circuits_calls`, carries them (section 3).
- **KiCad files are never edited by the agent.** A schematic or board change is
  advice in the final text ("change R3 to 4.7k in KiCad"). KiCad owns those files.

## 1. Tools

| MCP tool | RPC | Returns (trimmed for the model) |
|---|---|---|
| `circuits_project_open {path}` | `project.open` | name, sheets, board present |
| `circuits_inspect {ref}` | `inspect` | value, footprint, lib, pins with nets, `Sim.*` fields, board position |
| `circuits_sheet {sheet?}` | `view.sheet {svg: false}` | symbols: `{id, value, lib_id, pins: [{num, name, net}]}`, labels; no coordinates (the model does not need them) |
| `circuits_board` | `view.board {svg: false}` | outline bbox, thickness, footprints `{id, value, side, bbox}`, net list; no tracks |
| `circuits_check {kind: "erc" \| "drc"}` | `check.erc` / `check.drc` | violations `{type, severity, msg, items}`, capped at 50, with the total count |
| `circuits_spice {analysis, window_s?}` | `spice.run`, waits for `spice.done`, `spice.result` | per-device power `{avg_W, peak_W}`, the balance check, and vectors downsampled to at most 200 points each (min/max/final per vector always included) |
| `circuits_wiring {name?}` | `wiring.get` | the diagram |
| `circuits_fw_list` / `circuits_fw_read {name, file}` | `fw.list` / `fw.read` | sources |
| `circuits_fw_build {name, board}` | `fw.build` | ok, diagnostics `{file, line, col, severity, msg}`, size |
| `circuits_sim_run {firmware, wiring?, seconds, inputs?, expect?}` | `sim.script` (one call) | runs exactly `seconds` of SIMULATED time; `inputs: [{at_s, part, control, value}]` land at that simulated time; `expect: [{serial: regex}]` or `[{led: {id, min?, max?}, from_s?, to_s?}]` (on-time fraction over that window); returns serial (last 4 kB), final LED/servo/heater state, each expectation with `passed`, and overall `passed` |
| `circuits_power {source: "run" \| "estimate", supplies, board_supply_net?}` | `power.table` | `{components: {ref: {P_W, basis, notes, source?}}, duty, states}`; `run` uses the pin duties of the last run (`sim.stats`), `estimate` assumes every MCU pin low. Board chips are always `basis: "estimate"` (datasheet currents, cited per number in `source`) |

`sim.input` also takes `at_s` (queued, applied at that simulated time), and
`sim.expect {led: {..., window_s}}` averages on-time over a trailing window of
simulated time; a single ~33 ms frame reads 0 or 1 for a slow blink.

| `circuits_link_plan {link_id, include?, min_power_W?, source, supplies, board_supply_net}` | `link.plan` | dry run: the parts and power parameters a push would put in anvil, and why each other component is left out |
| `circuits_link_study {link_id, ...}` | `link.study_template` | a steady heat study plus the regions it needs, for a `calls` proposal to the ENGINE (`region.set`, `study.put`) |
| `circuits_link_temperatures {link_id, study, sensor?, heater?}` | `link.temperatures` | mean temperature per linked component, the study's checks and stale links, and (with sensor + heater) the Run-stage heater coupling `r_th_K_per_W` |

`link.push` is not a tool: it changes the anvil model, so it is only ever a
`circuits_calls` proposal (section 3).

Timeouts are in **simulated** seconds for `sim.expect`, because the AVR and RP2040
cores run faster or slower than real time depending on load. The ESP32 runs in
real time only, so an ESP32 `circuits_sim_run` takes as long as `seconds`.

## 2. Things the model must be told (system prompt lines)

- Board power numbers with `basis: "estimate"` come from datasheet modes, not from
  the emulator. Say so whenever you quote them.
- ngspice power with `balance.ok == false` is a failed check. Report it; do not
  use the numbers. `balance.ok == null` means the circuit has ideal XSPICE blocks
  and the balance does not apply.
- The Run stage is digital and ideal, like Wokwi: no currents, no LED forward drop.
  Analog questions go to `circuits_spice`.
- ESP32 limits: RTC-capable pins (0, 2, 4, 12–15, 25–27, 32–39) do not get internal
  pull-ups in the emulator, I2C reads return 0xFF, and there is no Wi-Fi.

## 3. Proposal kind `circuits_calls`

```json
{"id": "p2", "title": "Fix the debounce in heater.ino", "why": "...",
 "kind": "circuits_calls",
 "calls": [{"method": "fw.write", "params": {"name": "heater", "file": "heater.ino", "text": "..."}},
           {"method": "fw.build", "params": {"name": "heater"}}]}
```

- Accepting runs the calls in order against ws://127.0.0.1:7880 and stops at the first error,
  the same as the engine's `calls` kind.
- Allowed methods: `fw.write`, `fw.build`, `wiring.op`, `wiring.undo`, `wiring.redo`,
  `link.push`. Anything else is a malformed proposal and is dropped by the agent
  layer's validation.
- `link.push` (step 5) creates or updates the anvil link, so it is only ever a proposal,
  per anvil CONTRACT section 40 ("update only on the user's Update").
