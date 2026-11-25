// One running board: the MCU core, the parts wired to it, and the frames the
// app draws.
//
// Electrical model: digital and ideal, like Wokwi. Every net gets a voltage
// from (in order) a power rail, an MCU output pin, or a potentiometer wiper;
// otherwise it floats, and an MCU input on a floating net reads its pull-up
// (high), pull-down or low. A pressed button joins its two sides into one net.
// An LED is lit when its anode net is more than 1.5 V above its cathode net.
// There is no current, no resistance and no LED forward drop: analog
// behaviour is ngspice's job (plan section 6.5).

import type { Board } from './boards/board.ts';
import { Uno } from './boards/uno.ts';
import { Pico } from './boards/pico.ts';
import { Esp32 } from './boards/esp32.ts';
import { homedir } from 'node:os';
import { SSD1306 } from './ssd1306.ts';
import { buildNets, Nets, type Wiring, type Part } from './wiring.ts';

type Led = { id: string; on: boolean; since: number; acc: number };
type Servo = { id: string; high: boolean; rise: number; pulseUs: number | null };

// MOSFET + heater element as one Run-stage part, with a first-order thermal
// model: C dT/dt = P_on * on - (T - T_amb) / R_th, tau = R_th * C. Integrated
// exactly between events (the input is piecewise constant). This is a live
// stand-in for the board in the Run stage; anvil's FEM study is the real model.
type Heater = { id: string; on: boolean; T: number; t: number; P: number; Rth: number; tau: number;
                Ta: number; onAcc: number };
// 10 k NTC (B = 3950) on a divider with a fixed 10 k to GND, like the
// showcase schematic: OUT = VCC * 10k / (10k + R_ntc(T)).
type Ntc = { id: string; T: number; thermal: string | null; beta: number; r25: number; rFixed: number };

export type Frame = {
  frame: number;
  t_sim: number;
  state: 'running' | 'paused' | 'halted' | 'crashed';
  leds: Record<string, number>;
  servos: Record<string, number>;
  heaters?: Record<string, { T_C: number; on: boolean }>;
  displays: Record<string, { w: number; h: number; format: '1bit'; data_b64: string }>;
  serial: string;
  pins?: Record<string, number>;
};

export const BOARDS: Record<string, { image: 'hex' | 'uf2' | 'bin' }> = {
  'wokwi-arduino-uno': { image: 'hex' },
  'wokwi-arduino-nano': { image: 'hex' },   // same ATmega328P and pin names as the Uno
  'wokwi-pi-pico': { image: 'uf2' },
  'wokwi-esp32-devkit': { image: 'bin' },
};

function acHome() {
  return process.env.ANVIL_CIRCUITS_HOME
    ?? `${process.env.XDG_DATA_HOME ?? `${homedir()}/.local/share`}/anvil-circuits`;
}

export function makeBoard(type: string, image: string | Uint8Array, arduino = false): Board {
  if (type === 'wokwi-arduino-uno' || type === 'wokwi-arduino-nano') {
    return new Uno(typeof image === 'string' ? image : Buffer.from(image).toString('latin1'));
  }
  if (type === 'wokwi-pi-pico') {
    return new Pico(typeof image === 'string' ? Buffer.from(image, 'base64') : image, !arduino);
  }
  if (type === 'wokwi-esp32-devkit') {
    const h = acHome();
    return new Esp32({ host: `${h}/esp32/esp32-host`, rom: `${h}/esp32/pc-bios`,
      flashApp: typeof image === 'string' ? Buffer.from(image, 'base64') : image,
      emuMemory: process.env.ANVIL_CIRCUITS_EMU_MEM ?? '1G' });
  }
  throw new Error(`no emulator for ${type}; v1 boards: ${Object.keys(BOARDS).join(', ')}`);
}

export class Simulation {
  board: Board;
  mcuId: string;
  private wiring: Wiring;
  private parts: Map<string, Part>;
  private nets!: Nets;
  private pressed = new Set<string>();
  private pots = new Map<string, number>();
  private leds: Led[] = [];
  private servos: Servo[] = [];
  private oleds = new Map<string, SSD1306>();
  private heaters: Heater[] = [];
  // analog joystick: x, y in -1..1 (wipers HORZ/VERT between VCC and GND; -1 -> 0 V,
  // +1 -> VCC; y = +1 is up); pressed joins SEL to GND (active low, as on the module)
  private sticks = new Map<string, { x: number; y: number; pressed: boolean }>();
  // slide switch: position 0 joins pin 2 to pin 1, position 1 joins pin 2 to pin 3
  private slides = new Map<string, number>();
  private ntcs: Ntc[] = [];
  private serialOut = '';
  private frameNo = 0;
  private frameStart = 0;
  private evaluating = false;
  private script: string | null;
  // inputs queued for a simulated time: [at_s, part, control, value], sorted by at_s
  private timed: [number, string, string, unknown][] = [];
  // per MCU pin: fraction of time driven high since start (for power from duty)
  private pinHigh = new Map<string, { high: boolean; since: number; acc: number }>();
  // lockstep pin watch (stepPins): edges in the current step, last complete pulse
  private watch = new Map<string, { edges: [number, number][]; truncated: boolean; rise: number | null;
                                    lastPulseUs: number | null; level: number }>();
  private inputLevel = new Map<string, number>();
  private t0 = 0;
  private bootLog = '';

  // image: Intel HEX text for AVR, UF2 bytes (or base64 text) for RP2040
  // script: MicroPython source pasted into the REPL once its first prompt appears
  // arduino: the image is an Arduino build, not MicroPython (on the Pico: no REPL kick)
  constructor(wiring: Wiring, image: string | Uint8Array, script: string | null = null, arduino = false) {
    this.script = script;
    this.wiring = wiring;
    this.parts = new Map(wiring.parts.map((p) => [p.id, p]));
    const mcu = wiring.board
      ? this.parts.get(wiring.board)
      : wiring.parts.find((p) => p.type in BOARDS);
    if (!mcu || !(mcu.type in BOARDS)) {
      throw new Error(`v1 runs one board per diagram (${Object.keys(BOARDS).join(', ')}); none found`);
    }
    this.mcuId = mcu.id;
    this.board = makeBoard(mcu.type, image, arduino);
    for (const p of wiring.parts) {
      if (p.type === 'wokwi-led') this.leds.push({ id: p.id, on: false, since: 0, acc: 0 });
      if (p.type === 'wokwi-servo') this.servos.push({ id: p.id, high: false, rise: 0, pulseUs: null });
      if (p.type === 'wokwi-potentiometer') this.pots.set(p.id, Number(p.attrs?.value ?? 0.5));
      if (p.type === 'wokwi-ssd1306') this.oleds.set(p.id, new SSD1306(Number(p.attrs?.i2cAddress ?? 0x3c)));
      if (p.type === 'wokwi-analog-joystick') this.sticks.set(p.id, { x: 0, y: 0, pressed: false });
      if (p.type === 'wokwi-slide-switch') this.slides.set(p.id, Number(p.attrs?.value ?? 0) ? 1 : 0);
      if (p.type === 'anvil-heater') {
        const a = p.attrs ?? {};
        const Ta = Number(a.ambient_C ?? 25);
        this.heaters.push({ id: p.id, on: false, T: Number(a.initial_C ?? Ta), t: 0, P: Number(a.power_W ?? 3),
          Rth: Number(a.r_th_K_per_W ?? 25), tau: Number(a.tau_s ?? 60), Ta, onAcc: 0 });
      }
      if (p.type === 'wokwi-ntc-temperature-sensor') {
        const a = p.attrs ?? {};
        this.ntcs.push({ id: p.id, T: Number(a.temperature ?? 25), thermal: a.thermal ? String(a.thermal) : null,
          beta: Number(a.beta ?? 3950), r25: Number(a.r25 ?? 10000), rFixed: Number(a.r_fixed ?? 10000) });
      }
    }
    this.rebuild();
    this.board.onPinChange(() => this.evaluate());
    this.board.onSerial((t) => {
      this.serialOut += t;
      if (this.script !== null) {
        this.bootLog = (this.bootLog + t).slice(-16);
        if (this.bootLog.includes('>>> ')) {
          const code = this.script;
          this.script = null;
          // paste mode (Ctrl-E ... Ctrl-D): no auto-indent, runs as one block
          this.board.serialWrite([...Buffer.from(`\x05${code}\n\x04`, 'utf8')]);
        }
      }
    });
    this.attachI2C();
    this.evaluate();
  }

  // -- nets and levels -------------------------------------------------------
  private rebuild() {
    const sw: [string, string][] = [];
    for (const id of this.pressed) sw.push([`${id}:1.l`, `${id}:2.l`]);
    for (const [id, j] of this.sticks) if (j.pressed) sw.push([`${id}:SEL`, `${id}:GND`]);
    for (const [id, v] of this.slides) sw.push([`${id}:2`, `${id}:${v ? 3 : 1}`]);
    this.nets = buildNets(this.wiring, sw);
  }

  private netOf(part: string, pin: string) { return this.nets.find(`${part}:${pin}`); }

  private evaluate() {
    if (this.evaluating) return;
    this.evaluating = true;
    try {
      const b = this.board;
      const volts = new Map<string, number>();
      const pull = new Map<string, boolean>();
      const mcu = this.mcuId;
      for (const [pin, v] of Object.entries(b.rails)) volts.set(this.netOf(mcu, pin), v);
      for (const pin of b.pins) {
        const m = b.mode(pin);
        const n = this.netOf(mcu, pin);
        if (m === 'high' && !volts.has(n)) volts.set(n, b.vcc);
        else if (m === 'low' && !volts.has(n)) volts.set(n, 0);
        else if (m === 'pullup') pull.set(n, true);
        else if (m === 'pulldown' && !pull.has(n)) pull.set(n, false);
      }
      this.advanceHeaters(b.tSim);
      for (const n of this.ntcs) {
        const vcc = volts.get(this.netOf(n.id, 'VCC')), gnd = volts.get(this.netOf(n.id, 'GND'));
        const out = this.netOf(n.id, 'OUT');
        if (vcc === undefined || gnd === undefined || volts.has(out)) continue;
        const h = n.thermal ? this.heaters.find((x) => x.id === n.thermal) : undefined;
        const T = (h ? h.T : n.T) + 273.15;
        const r = n.r25 * Math.exp(n.beta * (1 / T - 1 / 298.15));
        volts.set(out, gnd + (vcc - gnd) * n.rFixed / (n.rFixed + r));
      }
      for (const [id, j] of this.sticks) {
        const hi = volts.get(this.netOf(id, 'VCC')), lo = volts.get(this.netOf(id, 'GND'));
        if (hi === undefined || lo === undefined) continue;
        for (const [pin, v] of [['HORZ', j.x], ['VERT', j.y]] as [string, number][]) {
          const n = this.netOf(id, pin);
          if (!volts.has(n)) volts.set(n, lo + ((v + 1) / 2) * (hi - lo));
        }
      }
      for (const [id, value] of this.pots) {
        const hi = volts.get(this.netOf(id, 'VCC')), lo = volts.get(this.netOf(id, 'GND'));
        const sig = this.netOf(id, 'SIG');
        if (hi !== undefined && lo !== undefined && !volts.has(sig)) volts.set(sig, lo + value * (hi - lo));
      }
      for (const pin of b.pins) {
        const m = b.mode(pin);
        if (m === 'high' || m === 'low' || m === undefined) continue;
        const n = this.netOf(mcu, pin);
        const v = volts.get(n);
        // async boards model their own pull resistors: leave floating pins alone
        if (v === undefined && b.async && !pull.has(n)) continue;
        const level = v !== undefined ? v > b.vcc / 2 : pull.get(n) ?? false;
        this.inputLevel.set(pin, level ? 1 : 0);
        b.input(pin, level, v ?? (level ? b.vcc : 0));
      }
      const now = b.tSim;
      for (const pin of b.pins) {
        const high = b.mode(pin) === 'high';
        const w = this.watch.get(pin);
        if (w) {
          const lvl = b.mode(pin) === 'high' ? 1 : (b.mode(pin) === 'low' ? 0 : (this.inputLevel.get(pin) ?? 0));
          if (lvl !== w.level) {
            if (w.edges.length < 64) w.edges.push([now, lvl]); else w.truncated = true;
            if (lvl === 1) w.rise = now;
            else if (w.rise !== null) { w.lastPulseUs = (now - w.rise) * 1e6; w.rise = null; }
            w.level = lvl;
          }
        }
        let st = this.pinHigh.get(pin);
        if (!st) { st = { high: false, since: now, acc: 0 }; this.pinHigh.set(pin, st); }
        if (high !== st.high) {
          if (st.high) st.acc += now - st.since;
          st.high = high;
          st.since = now;
        }
      }
      for (const led of this.leds) {
        const a = volts.get(this.netOf(led.id, 'A')), c = volts.get(this.netOf(led.id, 'C'));
        const on = a !== undefined && c !== undefined && a - c > 1.5;
        if (on !== led.on) {
          if (led.on) led.acc += now - Math.max(led.since, this.frameStart);
          led.on = on;
          led.since = now;
        }
      }
      for (const h of this.heaters) {
        h.on = (volts.get(this.netOf(h.id, 'IN')) ?? 0) > b.vcc / 2
          && volts.get(this.netOf(h.id, 'GND')) === 0;
      }
      for (const s of this.servos) {
        const high = (volts.get(this.netOf(s.id, 'PWM')) ?? 0) > b.vcc / 2;
        if (high && !s.high) s.rise = now;
        if (!high && s.high) s.pulseUs = (now - s.rise) * 1e6;
        s.high = high;
      }
    } finally {
      this.evaluating = false;
    }
  }

  private advanceHeaters(now: number) {
    for (const h of this.heaters) {
      const dt = now - h.t;
      if (dt <= 0) continue;
      const Tinf = h.Ta + (h.on ? h.P * h.Rth : 0);
      h.T = Tinf + (h.T - Tinf) * Math.exp(-dt / h.tau);
      if (h.on) h.onAcc += dt;
      h.t = now;
    }
  }

  private attachI2C() {
    const i2c = this.board.i2c;
    if (!i2c) return;
    const devs = new Map<number, SSD1306>();
    for (const [id, dev] of this.oleds) {
      if (this.netOf(id, 'DATA') === this.netOf(this.mcuId, i2c.sda)
          && this.netOf(id, 'CLK') === this.netOf(this.mcuId, i2c.scl)) devs.set(dev.addr, dev);
    }
    this.board.attachI2C(devs);
  }

  // -- inputs -------------------------------------------------------------
  input(part: string, control: string, value: unknown) {
    const p = this.parts.get(part);
    if (!p) throw new Error(`no part ${part}`);
    if (p.type === 'wokwi-pushbutton' && control === 'pressed') {
      if (value) this.pressed.add(part); else this.pressed.delete(part);
      this.rebuild();
    } else if (p.type === 'wokwi-analog-joystick' && (control === 'x' || control === 'y' || control === 'pressed')) {
      const j = this.sticks.get(part)!;
      if (control === 'pressed') { j.pressed = Boolean(value); this.rebuild(); }
      else j[control] = Math.min(1, Math.max(-1, Number(value)));
    } else if (p.type === 'wokwi-slide-switch' && control === 'position') {
      this.slides.set(part, Number(value) ? 1 : 0);
      this.rebuild();
    } else if (p.type === 'wokwi-ntc-temperature-sensor' && control === 'temperature') {
      const n = this.ntcs.find((x) => x.id === part)!;
      n.T = Number(value);
    } else if (p.type === 'wokwi-potentiometer' && control === 'value') {
      this.pots.set(part, Math.min(1, Math.max(0, Number(value))));
    } else {
      throw new Error(`${p.type} has no input ${control}`);
    }
    this.evaluate();
  }

  serialWrite(text: string) { this.board.serialWrite([...Buffer.from(text, 'utf8')]); }

  // -- running and frames ---------------------------------------------------
  get tSim() { return this.board.tSim; }

  // Queue an input for simulated time at_s. Stepped boards split runFor at that
  // instant; async boards (ESP32) apply it on the first frame at or after it.
  schedule(atS: number, part: string, control: string, value: unknown) {
    if (atS <= this.tSim) { this.input(part, control, value); return; }
    this.timed.push([atS, part, control, value]);
    this.timed.sort((a, b) => a[0] - b[0]);
  }

  private applyDue() {
    while (this.timed.length && this.timed[0][0] <= this.tSim + 1e-12) {
      const [, part, control, value] = this.timed.shift()!;
      this.input(part, control, value);
    }
  }

  private due = 0; // absolute simulated time the caller has asked for

  runFor(seconds: number) {
    this.due = Math.max(this.due, 0) + seconds;
    const end = this.due;
    while (this.tSim < end - 1e-12) {
      let next = this.timed.length ? Math.min(this.timed[0][0], end) : end;
      // thermal parts change between pin edges; re-evaluate every 10 ms of sim time
      if (this.heaters.length || this.ntcs.length) next = Math.min(next, this.tSim + 0.01);
      this.board.runUntil(next);
      this.applyDue();
      if (this.heaters.length || this.ntcs.length) this.evaluate();
    }
  }

  get async() { return Boolean(this.board.async); }

  stop() { this.board.stop?.(); }

  frame(state: Frame['state'] = 'running', pins = false): Frame {
    if (this.board.async) this.applyDue();
    const now = this.board.tSim;
    const span = Math.max(1e-9, now - this.frameStart);
    const leds: Record<string, number> = {};
    for (const led of this.leds) {
      const acc = led.acc + (led.on ? now - Math.max(led.since, this.frameStart) : 0);
      leds[led.id] = Math.round((acc / span) * 1000) / 1000;
      led.acc = 0;
    }
    const servos: Record<string, number> = {};
    for (const s of this.servos) {
      // Arduino Servo library defaults: 544 us = 0 deg, 2400 us = 180 deg
      if (s.pulseUs !== null) {
        servos[s.id] = Math.round(Math.min(180, Math.max(0, ((s.pulseUs - 544) / (2400 - 544)) * 180)) * 10) / 10;
      }
    }
    const displays: Frame['displays'] = {};
    for (const [id, d] of this.oleds) {
      if (!d.dirty) continue;
      d.dirty = false;
      displays[id] = { w: d.w, h: d.h, format: '1bit', data_b64: Buffer.from(d.frame()).toString('base64') };
    }
    this.advanceHeaters(now);
    const f: Frame = {
      frame: ++this.frameNo, t_sim: now, state, leds, servos, displays, serial: this.serialOut,
    };
    if (this.heaters.length) {
      f.heaters = {};
      for (const h of this.heaters) f.heaters[h.id] = { T_C: Math.round(h.T * 100) / 100, on: h.on };
    }
    if (pins) {
      f.pins = {};
      for (const p of this.board.pins) f.pins[p] = this.board.mode(p) === 'high' ? 1 : 0;
    }
    this.serialOut = '';
    this.frameStart = now;
    return f;
  }

  oled(id: string) { return this.oleds.get(id); }

  // Fraction of simulated time each MCU pin was driven high since `since_s`
  // (default: the start). Pins never driven high are left out.
  // Lockstep: apply inputs now, run exactly `seconds`, report per pin what happened in
  // the step. Only stepped boards (AVR, RP2040) can do this; the ESP32 runs free.
  stepPins(seconds: number, pins: string[], inputs: { part: string; control: string; value: unknown }[] = []) {
    if (this.board.async) throw new Error('esp32 cannot lockstep; see EMULATOR_TIMING.md');
    return this.stepPinsInner(seconds, pins, inputs);
  }

  // trace: sample the PC every `every` cycles over the call (AVR only); watch: read
  // globals at the end ({name, addr, size} resolved by the service from the ELF)
  traceStart(every: number | undefined) {
    const b = this.board as any;
    if (!every) return;
    if (typeof b.setSampling !== 'function') throw new Error('line trace is AVR-only for now');
    b.setSampling(every);
  }

  traceEnd(every: number | undefined, watch: { name: string; addr: number; size: number }[]) {
    const b = this.board as any;
    const out: Record<string, unknown> = {};
    if (every) { out.pc_hits = b.takeSamples(); b.setSampling(0); }
    if (watch.length) {
      if (typeof b.readData !== 'function') throw new Error('watch is AVR-only for now');
      out.vars_raw = Object.fromEntries(watch.map((w) => [w.name, b.readData(w.addr, w.size)]));
    }
    return out;
  }

  private stepPinsInner(seconds: number, pins: string[], inputs: { part: string; control: string; value: unknown }[] = []) {
    for (const i of inputs) {
      // {serial: "text"} feeds the UART RX at the start of the step (CR-motion-3, item 5)
      if ((i as any).serial !== undefined) this.serialWrite(String((i as any).serial));
      else this.input(i.part, i.control, i.value);
    }
    for (const p of pins) {
      if (!this.board.pins.includes(p)) throw new Error(`no pin ${p} on this board`);
      if (!this.watch.has(p)) {
        const m = this.board.mode(p);
        const lvl = m === 'high' ? 1 : m === 'low' ? 0 : (this.inputLevel.get(p) ?? 0);
        this.watch.set(p, { edges: [], truncated: false, rise: lvl === 1 ? this.tSim : null, lastPulseUs: null, level: lvl });
      }
      const w = this.watch.get(p)!;
      w.edges = []; w.truncated = false;
    }
    const t0 = this.tSim;
    const before = new Map(pins.map((p) => [p, this.highTime(p)]));
    this.runFor(seconds);
    const span = Math.max(1e-12, this.tSim - t0);
    const out: Record<string, unknown> = {};
    for (const p of pins) {
      const w = this.watch.get(p)!;
      const duty = (this.highTime(p) - before.get(p)!) / span;
      out[p] = { level: w.level, duty: Math.round(Math.min(1, Math.max(0, duty)) * 1e6) / 1e6,
                 last_pulse_us: w.lastPulseUs === null ? null : Math.round(w.lastPulseUs * 1000) / 1000,
                 edges: w.edges, ...(w.truncated ? { edges_truncated: true } : {}) };
    }
    return { t_sim: this.tSim, pins: out };
  }

  // What the app would have drawn: serial since the last call, LED brightness and
  // servo angle over it, changed displays, heater state. Used by lockstep replies,
  // because while a caller owns the clock no sim.frame is pushed.
  display() {
    const f = this.frame('paused');
    return { serial: f.serial, leds: f.leds, servos: f.servos, displays: f.displays,
             ...(f.heaters ? { heaters: f.heaters } : {}) };
  }

  // Several lockstep sub-steps in one call (anvil-motion's one-way coupling: nothing
  // flows back, so this is bit-identical to calling stepPins `n` times, minus the
  // round trips). Inputs apply at the start of the first sub-step only.
  stepPinsSub(seconds: number, sub: number, pins: string[],
              inputs: { part: string; control: string; value: unknown }[] = []) {
    if (!(sub >= 0.0005)) throw new Error('sub must be >= 0.0005 s');
    const n = Math.round(seconds / sub);
    if (n < 1 || Math.abs(n * sub - seconds) > 1e-9) throw new Error(`seconds (${seconds}) must be a whole multiple of sub (${sub})`);
    const steps: { t_sim: number; pins: Record<string, unknown> }[] = [];
    for (let i = 0; i < n; i++) steps.push(this.stepPins(sub, pins, i === 0 ? inputs : []));
    const whole: Record<string, unknown> = {};
    for (const p of pins) {
      const per = steps.map((st) => st.pins[p] as any);
      const edges: [number, number][] = [];
      let truncated = false;
      for (const q of per) {
        for (const e of q.edges) { if (edges.length < 64) edges.push(e); else truncated = true; }
        if (q.edges_truncated) truncated = true;
      }
      const last = per[per.length - 1];
      whole[p] = { level: last.level,
                   duty: Math.round((per.reduce((a, q) => a + q.duty, 0) / per.length) * 1e6) / 1e6,
                   last_pulse_us: last.last_pulse_us, edges, ...(truncated ? { edges_truncated: true } : {}) };
    }
    return { t_sim: this.tSim, pins: whole, steps, display: this.display() };
  }

  private highTime(pin: string) {
    const st = this.pinHigh.get(pin);
    if (!st) return 0;
    return st.acc + (st.high ? this.tSim - st.since : 0);
  }

  stats(sinceS = 0) {
    const now = this.board.tSim;
    const span = Math.max(1e-9, now - Math.max(sinceS, this.t0));
    const duty: Record<string, number> = {};
    for (const [pin, st] of this.pinHigh) {
      const d = (st.acc + (st.high ? now - st.since : 0)) / span;
      if (d > 0) duty[pin] = Math.round(Math.min(1, d) * 10000) / 10000;
    }
    return { t_sim: now, span_s: span, duty, board: this.mcuId };
  }
}
