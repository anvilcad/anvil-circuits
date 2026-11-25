# Wiring diagrams

A wiring diagram says which MCU board the firmware runs on and which parts hang off its
pins. The emulator (`sim.start`, `sim.script`, `sim.step`) runs the firmware against it.

## Where it lives

`<project dir>/wiring/<name>.wiring.json`, next to the `.kicad_pro`. `wiring.list` returns
the names and the directory. A Wokwi `diagram.json` saved as `wiring/<name>.diagram.json`
is read too (its `connections` and `top`/`left` are understood).

If no `wiring` name is given, `main` is used.

## Format

```json
{
  "name": "mini",
  "revision": 1,
  "board": "nano",
  "parts": [
    {"type": "wokwi-arduino-nano", "id": "nano"},
    {"type": "wokwi-led", "id": "led1"}
  ],
  "wires": [
    {"from": "led1:A", "to": "nano:4"},
    ["led1:C", "nano:GND.1"]
  ]
}
```

| Field | Meaning |
|---|---|
| `board` | The **id** of the board part. It may be left out when there is exactly one board part. A board part's *type* is accepted when exactly one part has it, with a warning in the reply. |
| `parts[].type` | One of the supported types (below). |
| `parts[].id` | Your name for the part; wire endpoints use it. |
| `wires[]` | Any of: `{"from": "led1:A", "to": "nano:4"}`; Wokwi's `["led1:A", "nano:4", "green", [route]]`; `{"a": ..., "b": ...}`; `{"from": {"part": "led1", "pin": "A"}, "to": {...}}`. All are stored as `{id, from, to, color?}`. Each end is `part:pin`, and the pin must exist on that part type. |
| `revision` | Bumped by `wiring.op`; 0 for a new diagram. |

Boards and what firmware they take (the firmware folder decides: `<name>.ino` or `main.py`):

| Board | Arduino sketch | MicroPython `main.py` |
|---|---|---|
| `wokwi-arduino-uno`, `wokwi-arduino-nano` | yes (arduino:avr) | no |
| `wokwi-pi-pico` | yes (arduino-pico 6.4.0; `Serial` is USB, `Serial1` is UART0 on GP0/GP1) | yes |
| `wokwi-esp32-devkit` | no | yes |
 Parts: LED, pushbutton,
potentiometer, servo, SSD1306 display, NTC, analog joystick, slide switch, anvil heater;
`wiring.list` returns the exact type names.

## Pin names

| Type | Pins |
|---|---|
| `wokwi-arduino-uno` / `-nano` | digital pins as bare numbers `0`..`13` (not `D4`), `A0`..`A5` (Nano also `A6`, `A7`), `5V`, `3.3V`, `VIN`, `GND.1`..`GND.3`, `AREF`, `RESET` |
| `wokwi-pi-pico` | `GP0`..`GP22`, `GP25`..`GP28`, `3V3`, `VBUS`, `VSYS`, `GND.1` |
| `wokwi-esp32-devkit` | `GPIO0`..`GPIO39` (those that exist and are not flash), `3V3`, `5V`, `VIN`, `GND.1` |
| `wokwi-led` | `A`, `C` |
| `wokwi-pushbutton` | `1.l`, `1.r`, `2.l`, `2.r` |
| `wokwi-potentiometer` | `VCC`, `SIG`, `GND` |
| `wokwi-servo` | `V+`, `PWM`, `GND` |
| `wokwi-ssd1306` | `DATA` (SDA), `CLK` (SCL), `VIN`, `3V3`, `GND`, `DC`, `RST`, `CS` |
| `wokwi-ntc-temperature-sensor` | `VCC`, `OUT`, `GND` |
| `wokwi-analog-joystick` | `VCC`, `VERT`, `HORZ`, `SEL`, `GND` |
| `wokwi-slide-switch` | `1`, `2`, `3` |
| `anvil-heater` | `IN`, `VCC`, `GND` |

A wrong pin is refused with the list of valid ones. Only `GND.1` is accepted on the Pico and
ESP32 because only that one is joined to ground in the emulator; another GND would float.

## Building one without writing JSON

`wiring.op {name, op: "part.add", part: {type, id}}` and
`wiring.op {name, op: "wire.add", from, to}` create and save the file; `wiring.undo` and
`wiring.redo` step back and forth.

## Errors you can get, and what they mean

| Message | Fix |
|---|---|
| `no wiring 'x': expected .../wiring/x.wiring.json` | Create that file, or build it with `wiring.op`. The message lists the wirings that do exist. |
| `board 'y' is not a part id; board parts here: [...]` | Set `board` to one of the listed ids. |
| `part 'z' is not in parts [...]` | Add the part or fix the endpoint. |
| `wokwi-led 'led' has no pin 'anode'; valid pins: ['A', 'C']` | Use a listed pin. |
| `wire #n ... has an unknown shape` | Use one of the wire forms above. |
| `unsupported part types [...]` | Use a type from the list in the message. |

## Limitations

- `D4` is not accepted for `4` on Arduino boards; the error says so.
- A Wokwi diagram's attributes (`attrs`, e.g. LED colour) are kept but not all are used.
- A diagram has one board. Two MCUs talking to each other are not emulated.
