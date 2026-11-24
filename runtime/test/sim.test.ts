// Runs real Arduino firmware (compiled from test/sketches, hex in fixtures/)
// against the wiring model and checks what a user would see.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { Simulation } from '../src/sim.ts';
import type { Wiring } from '../src/wiring.ts';

const hex = (n: string) => readFileSync(new URL(`./fixtures/${n}.hex`, import.meta.url), 'utf8');
const uno = { id: 'uno', type: 'wokwi-arduino-uno' };

test('blink: LED on D13 is lit half the time and serial says on/off', () => {
  const w: Wiring = {
    parts: [uno, { id: 'led1', type: 'wokwi-led' }],
    wires: [{ id: 'w1', from: 'uno:13', to: 'led1:A' }, { id: 'w2', from: 'led1:C', to: 'uno:GND.1' }],
  };
  const s = new Simulation(w, hex('blink'));
  s.frame();
  s.runFor(0.25);
  assert.equal(s.frame().leds.led1, 1); // first 500 ms: on
  s.runFor(0.5);
  const f = s.frame();
  assert.ok(Math.abs(f.leds.led1 - 0.5) < 0.01, `brightness ${f.leds.led1}`); // 250 on + 250 off
  s.runFor(2.0);
  const g = s.frame();
  assert.ok(Math.abs(g.leds.led1 - 0.5) < 0.01);
  assert.match(f.serial + g.serial, /off\r\non/);
});

test('LED with no path to ground stays dark', () => {
  const w: Wiring = { parts: [uno, { id: 'led1', type: 'wokwi-led' }], wires: [{ id: 'w1', from: 'uno:13', to: 'led1:A' }] };
  const s = new Simulation(w, hex('blink'));
  s.runFor(0.25);
  assert.equal(s.frame().leds.led1, 0);
});

test('button with pull-up: pressing lights the LED and reports down/up', () => {
  const w: Wiring = {
    parts: [uno, { id: 'btn', type: 'wokwi-pushbutton' }, { id: 'led', type: 'wokwi-led' }],
    wires: [
      { id: 'a', from: 'uno:2', to: 'btn:1.l' }, { id: 'b', from: 'btn:2.r', to: 'uno:GND.2' },
      { id: 'c', from: 'uno:13', to: 'led:A' }, { id: 'd', from: 'led:C', to: 'uno:GND.1' },
    ],
  };
  const s = new Simulation(w, hex('button'));
  s.runFor(0.05);
  let f = s.frame();
  assert.equal(f.leds.led, 0);
  assert.match(f.serial, /up/);
  s.input('btn', 'pressed', true);
  s.runFor(0.05);
  f = s.frame();
  assert.ok(f.leds.led > 0.99, `led ${f.leds.led}`);
  assert.match(f.serial, /down/);
  s.input('btn', 'pressed', false);
  s.runFor(0.05);
  assert.match(s.frame().serial, /up/);
});

test('pot: ADC follows the wiper and PWM brightness follows the ADC', () => {
  const w: Wiring = {
    parts: [uno, { id: 'pot', type: 'wokwi-potentiometer', attrs: { value: 0.25 } }, { id: 'led', type: 'wokwi-led' }],
    wires: [
      { id: 'a', from: 'pot:VCC', to: 'uno:5V' }, { id: 'b', from: 'pot:GND', to: 'uno:GND.1' },
      { id: 'c', from: 'pot:SIG', to: 'uno:A0' },
      { id: 'd', from: 'uno:9', to: 'led:A' }, { id: 'e', from: 'led:C', to: 'uno:GND.2' },
    ],
  };
  const s = new Simulation(w, hex('pot'));
  s.runFor(0.2);
  s.frame();
  s.runFor(0.2);
  let f = s.frame();
  const adc = Number([...f.serial.matchAll(/adc (\d+)/g)].at(-1)![1]);
  assert.ok(Math.abs(adc - 0.25 * 1023) <= 2, `adc ${adc}`);
  assert.ok(Math.abs(f.leds.led - 0.25) < 0.03, `pwm brightness ${f.leds.led}`);
  s.input('pot', 'value', 0.75);
  s.runFor(0.2);
  s.frame();
  s.runFor(0.2);
  f = s.frame();
  assert.ok(Math.abs(f.leds.led - 0.75) < 0.03, `pwm brightness ${f.leds.led}`);
});

test('servo follows write(0/90/180)', () => {
  const w: Wiring = {
    parts: [uno, { id: 'sv', type: 'wokwi-servo' }],
    wires: [{ id: 'a', from: 'uno:9', to: 'sv:PWM' }, { id: 'b', from: 'sv:GND', to: 'uno:GND.1' }],
  };
  const s = new Simulation(w, hex('servo'));
  const angles: number[] = [];
  for (const t of [0.3, 0.4, 0.4]) { s.runFor(t); angles.push(s.frame().servos.sv); }
  assert.deepEqual(angles.map((a) => Math.round(a / 5) * 5), [0, 90, 180]);
});

test('SSD1306 over I2C shows what Adafruit_SSD1306 drew', () => {
  const w: Wiring = {
    parts: [uno, { id: 'oled', type: 'wokwi-ssd1306' }],
    wires: [
      { id: 'a', from: 'uno:A4', to: 'oled:DATA' }, { id: 'b', from: 'uno:A5', to: 'oled:CLK' },
      { id: 'c', from: 'oled:GND', to: 'uno:GND.1' }, { id: 'd', from: 'oled:VIN', to: 'uno:5V' },
    ],
  };
  const s = new Simulation(w, hex('oled'));
  s.runFor(1.0);
  const f = s.frame();
  assert.match(f.serial, /drawn/);
  const d = s.oled('oled')!;
  let lit = 0;
  for (let y = 0; y < 64; y++) for (let x = 0; x < 128; x++) lit += d.pixel(x, y);
  assert.equal(lit, 101); // 10x10 square + one pixel
  assert.equal(d.pixel(5, 5), 1);
  assert.equal(d.pixel(14, 14), 1);
  assert.equal(d.pixel(15, 15), 0);
  assert.equal(d.pixel(100, 50), 1);
  assert.ok(f.displays.oled && f.displays.oled.format === '1bit');
});

test('serial input reaches the firmware', () => {
  const s = new Simulation({ parts: [uno], wires: [] }, hex('echo'));
  s.runFor(0.05);
  assert.match(s.frame().serial, /ready/);
  s.serialWrite('abc');
  s.runFor(0.05);
  assert.equal(s.frame().serial, 'ABC');
});

test('inputs scheduled at a simulated time land exactly then', () => {
  const w: Wiring = {
    parts: [uno, { id: 'btn', type: 'wokwi-pushbutton' }, { id: 'led', type: 'wokwi-led' }],
    wires: [
      { id: 'a', from: 'uno:2', to: 'btn:1.l' }, { id: 'b', from: 'btn:2.r', to: 'uno:GND.2' },
      { id: 'c', from: 'uno:13', to: 'led:A' }, { id: 'd', from: 'led:C', to: 'uno:GND.1' },
    ],
  };
  const s = new Simulation(w, hex('button'));
  s.schedule(0.3, 'btn', 'pressed', true);
  s.schedule(0.5, 'btn', 'pressed', false);
  s.runFor(0.2); assert.equal(s.frame().leds.led, 0);
  s.runFor(0.2); const f = s.frame();          // 0.2..0.4 s: pressed from 0.3
  assert.ok(Math.abs(f.leds.led - 0.5) < 0.02, `led ${f.leds.led}`);
  s.runFor(0.2); const g = s.frame();          // 0.4..0.6 s: released at 0.5
  assert.ok(Math.abs(g.leds.led - 0.5) < 0.02, `led ${g.leds.led}`);
});

test('pin duty: PWM at analogWrite(64) reads about 25 % high', () => {
  const w: Wiring = {
    parts: [uno, { id: 'pot', type: 'wokwi-potentiometer', attrs: { value: 0.25 } }],
    wires: [{ id: 'a', from: 'pot:VCC', to: 'uno:5V' }, { id: 'b', from: 'pot:GND', to: 'uno:GND.1' },
            { id: 'c', from: 'pot:SIG', to: 'uno:A0' }],
  };
  const s = new Simulation(w, hex('pot'));
  s.runFor(1.0);
  const st = s.stats();
  assert.ok(Math.abs(st.duty['9'] - 0.25) < 0.02, `duty ${st.duty['9']}`);
  assert.ok(!('13' in st.duty));
});

test('closed loop: PI firmware holds the heater module at 60 C through the NTC', () => {
  const w: Wiring = {
    parts: [{ id: 'nano', type: 'wokwi-arduino-nano' },
      { id: 'heat', type: 'anvil-heater', attrs: { power_W: 3.06, r_th_K_per_W: 25, tau_s: 5, ambient_C: 25 } },
      { id: 'ntc', type: 'wokwi-ntc-temperature-sensor', attrs: { thermal: 'heat' } },
      { id: 'led', type: 'wokwi-led' }],
    wires: [
      { id: 'a', from: 'nano:9', to: 'heat:IN' }, { id: 'b', from: 'heat:GND', to: 'nano:GND.1' },
      { id: 'c', from: 'ntc:VCC', to: 'nano:5V' }, { id: 'd', from: 'ntc:GND', to: 'nano:GND.2' },
      { id: 'e', from: 'ntc:OUT', to: 'nano:A0' },
      { id: 'f', from: 'nano:13', to: 'led:A' }, { id: 'g', from: 'led:C', to: 'nano:GND.1' }],
  };
  const s = new Simulation(w, hex('heater'));
  s.runFor(30);                      // 6 time constants
  s.frame();
  const before = s.stats();
  s.runFor(5);
  const f = s.frame();
  const T = f.heaters!.heat.T_C;
  assert.ok(Math.abs(T - 60) < 1.5, `held at ${T} C`);
  // steady state: duty x 3.06 W x 25 K/W = 35 K
  const temps = [...f.serial.matchAll(/T=([\d.]+)/g)].map((m) => Number(m[1]));
  assert.ok(temps.length >= 4 && temps.every((t) => Math.abs(t - 60) < 2), `firmware read ${temps}`);
  const d9 = s.stats().duty['9'];
  assert.ok(Math.abs(d9 - 35 / (3.06 * 25)) < 0.06, `duty ${d9} vs ${35 / 76.5}`);
  assert.ok(before.t_sim < s.tSim);
});

test('lockstep pin summary: servo pulse per 1 ms step, held between edges', () => {
  const w: Wiring = { parts: [uno, { id: 'sv', type: 'wokwi-servo' }],
    wires: [{ id: 'a', from: 'uno:9', to: 'sv:PWM' }, { id: 'b', from: 'sv:GND', to: 'uno:GND.1' }] };
  const s = new Simulation(w, hex('servo'));
  let withPulse = 0;
  let last: any = null;
  for (let i = 0; i < 300; i++) {           // 0.3 s in 1 ms steps: firmware holds write(0)
    const r = s.stepPins(0.001, ['9']);
    const p = r.pins['9'] as any;
    if (p.edges.length) withPulse++;
    last = p;
  }
  // absolute stepping: off by at most one instruction (<= 4 cycles = 250 ns), never accumulating
  assert.ok(Math.abs(s.tSim - 0.3) <= 250e-9, `tSim ${s.tSim}`);
  // 50 Hz servo: edges in only some steps, but the last complete pulse persists
  assert.ok(withPulse > 10 && withPulse < 60, `steps with edges ${withPulse}`);
  assert.ok(last.last_pulse_us !== null && Math.abs(last.last_pulse_us - 544) < 5, `pulse ${last.last_pulse_us}`);
});

test('lockstep: inputs at the start of the step, duty over the step, edge cap', () => {
  const w: Wiring = {
    parts: [uno, { id: 'pot', type: 'wokwi-potentiometer', attrs: { value: 0.0 } }],
    wires: [{ id: 'a', from: 'pot:VCC', to: 'uno:5V' }, { id: 'b', from: 'pot:GND', to: 'uno:GND.1' },
            { id: 'c', from: 'pot:SIG', to: 'uno:A0' }],
  };
  const s = new Simulation(w, hex('pot'));
  s.stepPins(0.2, ['9']);
  const r = s.stepPins(0.2, ['9'], [{ part: 'pot', control: 'value', value: 0.5 }]);
  // the firmware reads A0 every 50 ms, so the new duty shows from the next step on
  const r2 = s.stepPins(0.2, ['9']);
  assert.ok(Math.abs((r2.pins['9'] as any).duty - 0.5) < 0.03, `duty ${(r2.pins['9'] as any).duty}`);
  // 490 Hz PWM over 0.2 s is ~196 edges: capped at 64 and flagged
  assert.equal((r2.pins['9'] as any).edges.length, 64);
  assert.equal((r2.pins['9'] as any).edges_truncated, true);
  assert.ok(r.t_sim < r2.t_sim);
  assert.throws(() => s.stepPins(0.001, ['99']), /no pin 99/);
});

test('stepping by amounts that are not whole cycles always advances (no spin)', () => {
  // Regression: runUntil rounded to the nearest cycle, so a target in the first half
  // of a cycle never advanced the core and Simulation.runFor spun forever.
  const s = new Simulation({ parts: [uno], wires: [] }, hex('blink'));
  for (let i = 0; i < 1000; i++) s.runFor(1.3e-8 * ((i % 7) + 1));  // fractions of a 62.5 ns cycle
  s.runFor(0.0012345678);
  assert.ok(s.tSim > 0.0012345678);
});

test('sub-steps in one call equal the same number of separate 1 ms steps', () => {
  const w: Wiring = { parts: [uno, { id: 'sv', type: 'wokwi-servo' }],
    wires: [{ id: 'a', from: 'uno:9', to: 'sv:PWM' }, { id: 'b', from: 'sv:GND', to: 'uno:GND.1' }] };
  const a = new Simulation(w, hex('servo'));
  const b = new Simulation(w, hex('servo'));
  const sep: any[] = [];
  for (let i = 0; i < 60; i++) sep.push((a.stepPins(0.001, ['9']).pins['9'] as any));
  const sub: any[] = [];
  for (let c = 0; c < 3; c++) for (const st of b.stepPinsSub(0.02, 0.001, ['9']).steps) sub.push(st.pins['9']);
  assert.equal(sub.length, 60);
  assert.deepEqual(sub, sep);                 // bit-identical: nothing flows back
  assert.equal(a.tSim, b.tSim);
  assert.throws(() => b.stepPinsSub(0.0215, 0.001, ['9']), /whole multiple/);
  assert.throws(() => b.stepPinsSub(0.001, 0.0001, ['9']), /sub must be/);
});

test('lockstep replies carry what the app would draw: serial since the last call, LEDs', () => {
  const w: Wiring = { parts: [uno, { id: 'led', type: 'wokwi-led' }],
    wires: [{ id: 'a', from: 'uno:13', to: 'led:A' }, { id: 'b', from: 'led:C', to: 'uno:GND.1' }] };
  const s = new Simulation(w, hex('blink'));
  const r1 = s.stepPinsSub(0.3, 0.001, ['13']);          // blink: on for the first 500 ms
  assert.match(r1.display.serial, /^on\r\n$/);
  assert.equal(r1.display.leds.led, 1);
  const r2 = s.stepPinsSub(0.4, 0.001, ['13']);          // 0.3-0.7 s: on until 0.5, then off
  assert.match(r2.display.serial, /^off\r\n$/);           // only what is new since the last call
  assert.ok(Math.abs(r2.display.leds.led - 0.5) < 0.01, `led ${r2.display.leds.led}`);
});

test('analog joystick and slide switch', () => {
  const w: Wiring = {
    parts: [uno, { id: 'js', type: 'wokwi-analog-joystick' }, { id: 'sw', type: 'wokwi-slide-switch' }],
    wires: [
      { id: 'a', from: 'js:VCC', to: 'uno:5V' }, { id: 'b', from: 'js:GND', to: 'uno:GND.1' },
      { id: 'c', from: 'js:HORZ', to: 'uno:A0' }, { id: 'd', from: 'js:VERT', to: 'uno:A1' },
      { id: 'e', from: 'js:SEL', to: 'uno:2' },
      { id: 'f', from: 'sw:1', to: 'uno:GND.2' }, { id: 'g', from: 'sw:3', to: 'uno:5V' },
      { id: 'h', from: 'sw:2', to: 'uno:3' }],
  };
  const s = new Simulation(w, hex('stick'));
  const last = (t: string) => t.trim().split('\n').at(-1)!;
  s.runFor(0.2);
  let line = last(s.frame().serial);
  assert.match(line, /x=51[12] y=51[12] sel=1 sw=0/, line);       // centred, released, switch at 0
  s.input('js', 'x', 1); s.input('js', 'y', -1); s.input('js', 'pressed', true);
  s.input('sw', 'position', 1);
  s.runFor(0.2);
  line = last(s.frame().serial);
  assert.match(line, /x=1023 y=0 sel=0 sw=1/, line);
});

test('lockstep inputs can carry serial text for the UART RX', () => {
  const s = new Simulation({ parts: [uno], wires: [] }, hex('echo'));
  s.stepPins(0.05, []);
  const r = s.stepPinsSub(0.05, 0.001, [], [{ serial: 'hi' } as any]);
  assert.match(r.display.serial, /HI/);
});
