# What the MCU emulators can honestly provide to a co-simulation

This is written for anvil-motion (MuJoCo, ~1 ms steps) and anyone else who wants to step
firmware and physics together. Numbers were measured on archserver on 2026-11-24 unless
marked "by construction".

## Summary

| | AVR (Uno, Nano: avr8js) | RP2040 (Pico: rp2040js) | ESP32 (lcgamboa QEMU) |
|---|---|---|---|
| Lockstep with an external clock | **yes**, exact | **yes**, exact | **no**: runs free in real time |
| Deterministic (same inputs, same result) | yes | yes | no (host scheduling) |
| Time resolution of a pin edge | 1 CPU cycle = 62.5 ns at 16 MHz, at instruction granularity (1-4 cycles) | 8 ns (125 MHz) | QEMU virtual-time stamp; delivered asynchronously |
| Jitter added by the emulator | none (cycle-exact; the firmware's own ISR jitter is reproduced) | none | host-dependent, milliseconds |
| Speed vs real time | 2.9-3.0x on archserver; 1 ms stepping costs nothing measurable (2.93x vs 3.01x unstepped, 341 us of host time per 1 ms step) | Arduino blink sketch (arduino-pico): 10x, mostly idle in `delay()`; MicroPython: 0.26x under heavy load | 1x (real time only) |
| Inputs at a given simulated time | yes (`sim.input {at_s}`: the core is split exactly there) | yes | applied on the first frame at or after the time (~33 ms granularity) |

Pico firmware can be an Arduino sketch (arduino-pico core, added 2026-11-25) or MicroPython.
Lockstep works for both. Line trace and global watch are AVR only.

## PWM and servo pulses

- **AVR `analogWrite`**: 8-bit duty (256 levels) at about 490 Hz (pins 3, 9, 10, 11) or 980 Hz
  (pins 5, 6), from the ATmega328P timers. The emulator reports the exact high time of every
  period, not a quantised duty.
- **Arduino `Servo` library (AVR)**: Timer1 at 2 MHz (prescaler 8), so pulse widths are set in
  0.5 us steps by the library (by construction). The emulator measures each pulse to one CPU
  cycle (62.5 ns). The default mapping is 544 us = 0 deg and 2400 us = 180 deg, so 0.5 us is
  0.05 deg. Tested: `write(0/90/180)` reads back 0/90/180 deg.
- **RP2040**: hardware PWM slices with 16-bit counters; the edge resolution is 8 ns (by
  construction). Untested with a servo library.
- **ESP32**: hardware LEDC PWM duty is NOT reported by the emulator. GPIO edges driven by
  software (bit-banging) are reported, with QEMU virtual-time stamps.

## Inputs a motion model would write back

- **Potentiometer / analog sensor**: AVR ADC 10-bit (5 V / 1024 = 4.9 mV); RP2040 12-bit;
  ESP32 ADC1 12-bit. These are set as a voltage on the net, at a simulated time on AVR and RP2040.
- **Limit switch**: a pin level (pull-ups are modelled), applied at a simulated time on AVR and RP2040.
- **Quadrature encoder**: no encoder part yet. On AVR and RP2040 it is straightforward (pin
  edges at exact simulated times, so any edge rate the firmware can count works). On ESP32 it
  is limited by the asynchronous delivery: edges faster than a few hundred Hz are unreliable.

## The lockstep API (built 2026-11-24, agreed with anvil-motion)

- `sim.start {firmware, wiring?, paused: true}` loads the firmware and holds it at t = 0.
- `sim.step {seconds, pins: ["9", "A0"], inputs?: [{part, control, value}]}`:
  - `inputs` apply at the START of the step.
  - The step runs exactly `seconds` of simulated time.
  - It replies `{t_sim, pins: {pin: {level, duty, last_pulse_us, edges, edges_truncated?}}}`.
  - `duty` is over the step.
  - `last_pulse_us` is the last COMPLETE high pulse. It is held across steps without edges and is null before the first one.
  - `edges` lists `[t, level]` pairs, capped at 64 per step.
  - Free-running stops on the first such call, and the emulator holds still between calls.
- Steps target ABSOLUTE simulated time. An instruction can overshoot a target by up to 4 cycles
  (250 ns). That overshoot is absorbed by the next step instead of adding up. Measured: 300 steps of
  1 ms end 62.5 ns past 0.3 s. Relative steps had drifted up to ~56 us.
- Measured round trip over JSON-RPC on archserver: 0.86 ms per 1 ms step, of which emulation is
  0.34 ms. A coupled run on its own is therefore about 1.16x real time, before the physics step's own
  cost.
- Servo pulses read 543.4-544.4 us for write(0). The +-0.5 us comes from the Servo library's own
  interrupt timing, reproduced cycle-accurately; it is not emulator noise.
- The ESP32 refuses with "esp32 cannot lockstep; see EMULATOR_TIMING.md".
- `sub` (asked for by anvil-motion): `sim.step {seconds: 0.02, sub: 0.001, pins}` also returns
  `steps`, a list of 20 per-millisecond summaries. These are bit-identical to 20 separate 1 ms
  calls when nothing flows back (tested). `seconds` must be a whole multiple of `sub`, and
  `sub` must be at least 0.5 ms. Measured with one servo on a loaded box: 0.40 ms of wall time per
  simulated ms, against 0.87 ms with 1 ms round trips.

## Live control (CR-motion-3, built 2026-11-24)

- Every `sim.step` with `pins` also returns `display`: `{serial, leds, servos, displays, heaters?}`.
  `serial` is the text emitted since the previous call; LED brightness and servo angle are over the
  call. While a caller owns the clock no `sim.frame` is pushed, so this is how the app sees the board.
- `sim.inputs {wiring?}` lists each part's controls:
  - pushbutton `pressed`;
  - potentiometer `value` (0 to 1);
  - analog joystick `x` and `y` (-1 to 1) and `pressed`;
  - slide switch `position`;
  - NTC `temperature`.
  All of them apply before the step runs.
- `trace: {every: 64}` and `watch: ["loops", "lastX:i16"]` (AVR only):
  - `lines: [{file, line, hits}]`: sketch lines with program-counter samples. Everything outside the
    sketch is summed as `{file: "library"}`.
  - `vars: {name: value}`: globals read at the end of the call. The type defaults by size (1 byte
    u8, 2 bytes i16, 4 bytes i32); `:f32` and the like override it. Locals are refused.
  - Cost of sampling every 64 cycles: about 1 % (3.41x against 3.46x realtime, servo sketch).
- An inputs entry of `{serial: "text"}` feeds the UART receiver at the start of the step. Text sent
  before the firmware has called `Serial.begin()` is dropped, as on real hardware: the receiver is
  not enabled yet. (anvil-motion found this with an input at t = 1 ms.) Send it after setup().
- `sim.inputs` entries carry `label` ("Button on D2") and `board_pins` (["D2"]), found by tracing
  the wiring to the board with power and ground left out.

## The original proposal

circuitsd already has `sim.step {seconds}` (runs exactly that much simulated time, then
pushes a frame) and `sim.input {..., at_s}`. For a 1 ms co-simulation the missing piece is a
per-step pin summary instead of the 30 Hz display frame:

```
sim.step {seconds: 0.001, pins: ["9", "10"]}
  -> {t_sim, pins: {"9": {"level": 0|1, "duty": 0..1 over the step,
                          "last_pulse_us": 1500.0, "edges": [[t, level], ...]}}}
```

Every field is exact on AVR and RP2040. On ESP32, `sim.step` cannot be honoured: the call
would return what happened in the last ~1 ms of real time, which is not lockstep. A motion
study that needs an ESP32 should run free and accept async sensor updates, or wait for a
QEMU `-icount` stepping mode that we have not built or measured.
