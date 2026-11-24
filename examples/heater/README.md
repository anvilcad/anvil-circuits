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
| `IRLZ44N.lib` | a VDMOS fitted to the datasheet's 25 mOhm at 5 V gate; not a vendor model |
| `firmware/heater/heater.ino` | PI controller, 10 Hz, setpoint 60 C, PWM on D9, NTC on A0 |
| `wiring/main.wiring.json` | the Run-stage diagram: Nano, heater module (Q1 + R5 as one part with a first-order thermal model), NTC coupled to it, status LED |

## The end-to-end story (what works today)

1. `sim.script {firmware: "heater", seconds: 300}`: the firmware runs on the
   emulated Nano; the heater module's temperature follows a first-order model
   (3.06 W on, 25 K/W, 60 s, a guess for a small case) and the NTC feeds it back.
   With a 5 s plant the test holds 58-60 C after 30 s of simulated time at a D9 duty
   of about 0.48 (steady state predicts 35 K / 76.5 K = 0.46).
2. `power.table {source: "run", supplies: {"+12V": 12}, board_supply_net: "+12V"}`:
   ngspice solves the board with the MCU's pins as sources, weighted by the measured
   duty. Measured at duty 0.4 (both D9 and D13): R5 1.224 W, Q1 0.57 mW, LED + R4
   6.4 mW; the Nano's LM1117 dropping 12 V to 5 V is about 0.30 W and the ATmega328P
   about 76 mW (datasheet/measured currents, basis "estimate").
3. Next (step 5, waiting on anvil's links): those powers go to anvil as heat in the
   board and case; the temperatures come back and replace the guessed R_th/tau.

Checked with KiCad itself (2026-11-24): ERC 0 violations, DRC 0 violations,
schematic/board parity 0 differences.

## Limitations

- The board is placed, not routed: DRC lists 19 unrouted connections. Routing is
  a KiCad job; the heat model in v1 does not use copper.
- The heater is 12 V / 47 R = 0.255 A, 3.06 W when fully on. That is a lot for a
  small printed case, which is the point of the demo.
- The Run-stage heater module's R_th and tau are guesses until anvil computes them.
- The NTC in the SPICE netlist is a fixed 10 k (25 C); its temperature dependence
  lives in the Run stage only.
