// Raspberry Pi Pico on rp2040js running stock MicroPython (UF2 installed by
// scripts/tools.sh under $ANVIL_CIRCUITS_HOME/firmware). Code goes in over the
// USB serial REPL in paste mode, exactly as a user's IDE would send it.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { Simulation } from '../src/sim.ts';
import type { Wiring } from '../src/wiring.ts';

const home = process.env.ANVIL_CIRCUITS_HOME ?? `${process.env.XDG_DATA_HOME ?? `${homedir()}/.local/share`}/anvil-circuits`;
const UF2 = `${home}/firmware/micropython-rpi-pico-1.29.0.uf2`;
const skip = existsSync(UF2) ? false : `MicroPython UF2 not installed (${UF2})`;

function boot(w: Wiring) {
  const s = new Simulation(w, new Uint8Array(readFileSync(UF2)));
  let out = '';
  for (let i = 0; i < 40 && !out.includes('>>>'); i++) { s.runFor(0.05); out += s.frame().serial; }
  assert.match(out, />>> /, 'MicroPython REPL did not come up');
  return s;
}
const paste = (s: Simulation, code: string) => s.serialWrite(`\x05${code}\n\x04`);

function runUntil(s: Simulation, re: RegExp, max = 3) {
  let out = '';
  for (let t = 0; t < max && !re.test(out); t += 0.05) { s.runFor(0.05); out += s.frame().serial; }
  return out;
}

const pico = { id: 'pico', type: 'wokwi-pi-pico' };

test('pico: GPIO output drives an LED with the timing the script asks for', { skip }, () => {
  const s = boot({ parts: [pico, { id: 'led', type: 'wokwi-led' }],
    wires: [{ id: 'a', from: 'pico:GP15', to: 'led:A' }, { id: 'b', from: 'led:C', to: 'pico:GND.1' }] });
  paste(s, 'from machine import Pin\nimport time\np=Pin(15,Pin.OUT)\np.value(1)\ntime.sleep_ms(200)\np.value(0)\nprint("done")');
  const levels: number[] = [];
  let out = '';
  // the paste-mode echo contains print("done") too; wait for the printed line
  for (let i = 0; i < 12 && !/\r\ndone\r\n/.test(out); i++) { s.runFor(0.05); const f = s.frame(); levels.push(f.leds.led); out += f.serial; }
  // about 200 ms lit (4 frames of 50 ms, the edges may straddle frames)
  const lit = levels.reduce((a, b) => a + b, 0) * 0.05;
  assert.ok(Math.abs(lit - 0.2) < 0.03, `lit ${lit} s from ${levels.join(' ')}`);
  assert.match(out, /done/);
});

test('pico: button with internal pull-up reads 1 released, 0 pressed', { skip }, () => {
  const s = boot({ parts: [pico, { id: 'btn', type: 'wokwi-pushbutton' }],
    wires: [{ id: 'a', from: 'pico:GP14', to: 'btn:1.l' }, { id: 'b', from: 'btn:2.l', to: 'pico:GND.1' }] });
  paste(s, 'from machine import Pin\nb=Pin(14,Pin.IN,Pin.PULL_UP)\nprint("v=%d" % b.value())');
  assert.match(runUntil(s, /v=\d/), /v=1/);
  s.input('btn', 'pressed', true);
  paste(s, 'print("v=%d" % b.value())');
  assert.match(runUntil(s, /v=\d/), /v=0/);
});

test('pico: ADC on GP26 follows a pot across 3.3 V', { skip }, () => {
  const s = boot({ parts: [pico, { id: 'pot', type: 'wokwi-potentiometer', attrs: { value: 0.5 } }],
    wires: [{ id: 'a', from: 'pot:VCC', to: 'pico:3V3' }, { id: 'b', from: 'pot:GND', to: 'pico:GND.1' },
            { id: 'c', from: 'pot:SIG', to: 'pico:GP26' }] });
  paste(s, 'from machine import ADC\na=ADC(26)\nprint("adc=%d" % a.read_u16())');
  const v = Number(runUntil(s, /adc=\d+/).match(/adc=(\d+)/)![1]);
  // read_u16 scales the 12-bit result to 16 bits
  assert.ok(Math.abs(v / 65535 - 0.5) < 0.01, `adc ${v}`);
});
