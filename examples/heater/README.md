# Heater controller showcase

An Arduino Nano on a 12 V carrier board switches a 47 R / 5 W heater resistor
through an IRLZ44N MOSFET. A 10 k NTC sits right under the heater on a divider
into A0. It is the end-to-end demo for anvil-circuits: run the firmware live,
get chip and MOSFET power, heat the board inside its printed case in anvil, and
bring the temperatures back.

| File | What |
|---|---|
| `heater.kicad_sch`, `heater.kicad_pcb`, `heater.kicad_pro` | real KiCad 10 files; open them in KiCad |
| `gen_kicad.py`, `gen_pcb.py`, `gen_board.sh` | how they were made (regenerate with `./gen_board.sh`) |

Checked with KiCad itself (2026-11-24): ERC 0 violations, DRC 0 violations,
schematic/board parity 0 differences.

## Limitations

- The board is placed, not routed: DRC lists 19 unrouted connections. Routing is
  a KiCad job; the heat model in v1 does not use copper.
- The heater is 12 V / 47 R = 0.255 A, 3.06 W when fully on. That is a lot for a
  small printed case, which is the point of the demo.
- Firmware, the Run-stage wiring and the thermal parts are not in yet.
