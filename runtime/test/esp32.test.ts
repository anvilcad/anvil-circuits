// ESP32 on lcgamboa's QEMU (esp32-host) with stock MicroPython. Unlike the
// AVR and RP2040 tests these run in real time: QEMU cannot be stepped, so the
// test waits on wall-clock time and checks against QEMU virtual time.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { setTimeout as sleep } from 'node:timers/promises';
import { Simulation } from '../src/sim.ts';
import type { Wiring } from '../src/wiring.ts';

const home = process.env.ANVIL_CIRCUITS_HOME ?? `${process.env.XDG_DATA_HOME ?? `${homedir()}/.local/share`}/anvil-circuits`;
const BIN = `${home}/firmware/micropython-esp32-1.29.0.bin`;
const HOST = `${home}/esp32/esp32-host`;
const skip = existsSync(BIN) && existsSync(HOST) ? false : 'ESP32 emulator or MicroPython image not installed';
const esp = { id: 'esp', type: 'wokwi-esp32-devkit' };

async function boot(w: Wiring, script: string) {
  const s = new Simulation(w, new Uint8Array(readFileSync(BIN)), script);
  return s;
}

async function collect(s: Simulation, until: (out: string) => boolean, maxWallS: number) {
  let out = '';
  const frames = [];
  const t0 = Date.now();
  while (Date.now() - t0 < maxWallS * 1000 && !until(out)) {
    await sleep(50);
    const f = s.frame();
    frames.push(f);
    out += f.serial;
  }
  return { out, frames };
}

test('esp32: GPIO2 blink reaches the LED with the scripted timing', { skip, timeout: 120_000 }, async () => {
  const w: Wiring = { parts: [esp, { id: 'led', type: 'wokwi-led' }],
    wires: [{ id: 'a', from: 'esp:GPIO2', to: 'led:A' }, { id: 'b', from: 'led:C', to: 'esp:GND.1' }] };
  const s = await boot(w, 'from machine import Pin\nimport time\np=Pin(2,Pin.OUT)\nfor i in range(10):\n    p.value(1); time.sleep_ms(100); p.value(0); time.sleep_ms(100)\nprint("blinked")');
  try {
    const { out, frames } = await collect(s, (o) => /\r\nblinked\r\n/.test(o), 90);
    assert.match(out, /blinked/, `no output: ${out.slice(-300)}`);
    // on-time integrated over QEMU virtual time: 10 x 100 ms
    const onS = frames.reduce((a, f, i) => a + f.leds.led * (f.t_sim - (frames[i - 1]?.t_sim ?? f.t_sim)), 0);
    assert.ok(Math.abs(onS - 1.0) < 0.15, `LED on ${onS.toFixed(3)} s of virtual time`);
  } finally { s.stop(); }
});

// GPIO18, not an RTC pin: pulls on RTC-capable pins (0, 2, 4, 12-15, 25-27,
// 32-39) go through RTC_IO registers the fork does not expose, so they are
// not modelled (stated in the board's limitations).
test('esp32: pull-up input reads the button', { skip, timeout: 120_000 }, async () => {
  const w: Wiring = { parts: [esp, { id: 'btn', type: 'wokwi-pushbutton' }],
    wires: [{ id: 'a', from: 'esp:GPIO18', to: 'btn:1.l' }, { id: 'b', from: 'btn:2.l', to: 'esp:GND.1' }] };
  const s = await boot(w, 'from machine import Pin\nimport time\nb=Pin(18,Pin.IN,Pin.PULL_UP)\nlast=-1\nfor i in range(400):\n    v=b.value()\n    if v!=last:\n        print("v=%d" % v); last=v\n    time.sleep_ms(10)\nprint("end")');
  try {
    let r = await collect(s, (o) => /v=1/.test(o), 60);
    assert.match(r.out, /v=1/, `released should read 1: ${r.out.slice(-200)}`);
    s.input('btn', 'pressed', true);
    r = await collect(s, (o) => /v=0/.test(o), 10);
    assert.match(r.out, /v=0/, 'pressed should read 0');
  } finally { s.stop(); }
});

test('esp32: hardware I2C writes reach an SSD1306', { skip, timeout: 120_000 }, async () => {
  const w: Wiring = { parts: [esp, { id: 'oled', type: 'wokwi-ssd1306' }],
    wires: [{ id: 'a', from: 'esp:GPIO21', to: 'oled:DATA' }, { id: 'b', from: 'esp:GPIO22', to: 'oled:CLK' }] };
  // display on, horizontal addressing, full window, then 0xFF to the first 8 columns of page 0
  const s = await boot(w, 'from machine import I2C, Pin\ni=I2C(0,scl=Pin(22),sda=Pin(21),freq=400000)\nprint("scan", i.scan())\ni.writeto(0x3c, bytes([0x00,0xAF,0x20,0x00,0x21,0,127,0x22,0,7]))\ni.writeto(0x3c, bytes([0x40]+[0xFF]*8))\nprint("sent")');
  try {
    const { out } = await collect(s, (o) => /\r\nsent\r\n/.test(o), 60);
    assert.match(out, /scan \[60\]/, `device not found on the bus: ${out.slice(-200)}`);
    await sleep(200);
    const d = s.oled('oled')!;
    assert.ok(d.on, 'display should be on');
    let lit = 0;
    for (let y = 0; y < 64; y++) for (let x = 0; x < 128; x++) lit += d.pixel(x, y);
    assert.equal(lit, 64); // 8 columns x 8 rows
  } finally { s.stop(); }
});
