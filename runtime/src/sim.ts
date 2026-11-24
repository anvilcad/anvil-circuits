// One running board: the MCU core, the parts wired to it, and the frames the
// app draws.
//
// Electrical model: digital and ideal, like Wokwi. Every net gets a voltage
// from (in order) a power rail, an MCU output pin, or a potentiometer wiper;
// otherwise it floats, and an MCU input on a floating net reads its pull-up
// (high) or low. A pressed button joins its two sides into one net. An LED is
// lit when its anode net is more than 1.5 V above its cathode net. There is
// no current, no resistance and no LED forward drop: analog behaviour is
// ngspice's job (plan section 6.5).

import { Uno, PINS, RAILS, PinState, FREQ } from './boards/uno.ts';
import { SSD1306 } from './ssd1306.ts';
import { buildNets, endpoint, Nets, type Wiring, type Part } from './wiring.ts';

type Led = { id: string; on: boolean; since: number; acc: number };
type Servo = { id: string; high: boolean; rise: number; pulseUs: number | null };

export type Frame = {
  frame: number;
  t_sim: number;
  state: 'running' | 'paused' | 'halted' | 'crashed';
  leds: Record<string, number>;
  servos: Record<string, number>;
  displays: Record<string, { w: number; h: number; format: '1bit'; data_b64: string }>;
  serial: string;
  pins?: Record<string, number>;
};

export class Simulation {
  mcu: Uno;
  mcuId: string;
  private wiring: Wiring;
  private parts: Map<string, Part>;
  private nets!: Nets;
  private pressed = new Set<string>();
  private pots = new Map<string, number>();
  private leds: Led[] = [];
  private servos: Servo[] = [];
  private oleds = new Map<string, SSD1306>();
  private serialOut = '';
  private frameNo = 0;
  private frameStart = 0;
  private evaluating = false;
  private rxQueue: number[] = [];

  constructor(wiring: Wiring, hex: string) {
    this.wiring = wiring;
    this.parts = new Map(wiring.parts.map((p) => [p.id, p]));
    const board = wiring.board
      ? this.parts.get(wiring.board)
      : wiring.parts.find((p) => p.type === 'wokwi-arduino-uno');
    if (!board || board.type !== 'wokwi-arduino-uno') {
      throw new Error('v1 runs one wokwi-arduino-uno per diagram; none found');
    }
    this.mcuId = board.id;
    this.mcu = new Uno(hex);
    for (const p of wiring.parts) {
      if (p.type === 'wokwi-led') this.leds.push({ id: p.id, on: false, since: 0, acc: 0 });
      if (p.type === 'wokwi-servo') this.servos.push({ id: p.id, high: false, rise: 0, pulseUs: null });
      if (p.type === 'wokwi-potentiometer') this.pots.set(p.id, Number(p.attrs?.value ?? 0.5));
      if (p.type === 'wokwi-ssd1306') this.oleds.set(p.id, new SSD1306(Number(p.attrs?.i2cAddress ?? 0x3c)));
    }
    this.rebuild();
    for (const port of Object.values(this.mcu.ports)) port.addListener(() => this.evaluate());
    this.mcu.usart.onByteTransmit = (b) => { this.serialOut += String.fromCharCode(b); };
    this.mcu.usart.onRxComplete = () => this.feedRx();
    this.attachI2C();
    this.evaluate();
  }

  // -- nets and levels -------------------------------------------------------
  private rebuild() {
    const sw: [string, string][] = [];
    for (const id of this.pressed) sw.push([`${id}:1.l`, `${id}:2.l`]);
    this.nets = buildNets(this.wiring, sw);
  }

  private netOf(part: string, pin: string) { return this.nets.find(`${part}:${pin}`); }

  private evaluate() {
    if (this.evaluating) return;
    this.evaluating = true;
    try {
      const volts = new Map<string, number>();
      const pullup = new Set<string>();
      const mcu = this.mcuId;
      for (const [pin, v] of Object.entries(RAILS)) volts.set(this.netOf(mcu, pin), v);
      for (const pin of Object.keys(PINS)) {
        const st = this.mcu.state(pin);
        const n = this.netOf(mcu, pin);
        if (st === PinState.High && !volts.has(n)) volts.set(n, 5);
        else if (st === PinState.Low && !volts.has(n)) volts.set(n, 0);
        else if (st === PinState.InputPullUp) pullup.add(n);
      }
      for (const [id, value] of this.pots) {
        const hi = volts.get(this.netOf(id, 'VCC')), lo = volts.get(this.netOf(id, 'GND'));
        const sig = this.netOf(id, 'SIG');
        if (hi !== undefined && lo !== undefined && !volts.has(sig)) volts.set(sig, lo + value * (hi - lo));
      }
      // inputs back into the MCU
      for (const pin of Object.keys(PINS)) {
        const st = this.mcu.state(pin);
        if (st !== PinState.Input && st !== PinState.InputPullUp) continue;
        const n = this.netOf(mcu, pin);
        const v = volts.get(n);
        const level = v !== undefined ? v > 2.5 : pullup.has(n);
        this.mcu.input(pin, level, v ?? (level ? 5 : 0));
      }
      const now = this.mcu.cpu.cycles;
      for (const led of this.leds) {
        const a = volts.get(this.netOf(led.id, 'A')), c = volts.get(this.netOf(led.id, 'C'));
        const on = a !== undefined && c !== undefined && a - c > 1.5;
        if (on !== led.on) {
          if (led.on) led.acc += now - Math.max(led.since, this.frameStart);
          led.on = on;
          led.since = now;
        }
      }
      for (const s of this.servos) {
        const high = (volts.get(this.netOf(s.id, 'PWM')) ?? 0) > 2.5;
        if (high && !s.high) s.rise = now;
        if (!high && s.high) s.pulseUs = ((now - s.rise) / FREQ) * 1e6;
        s.high = high;
      }
    } finally {
      this.evaluating = false;
    }
  }

  // -- I2C ----------------------------------------------------------------
  private attachI2C() {
    const twi = this.mcu.twi;
    const devs = new Map<number, SSD1306>();
    for (const [id, dev] of this.oleds) {
      const sda = this.netOf(id, 'DATA'), scl = this.netOf(id, 'CLK');
      // on the Uno, hardware I2C is A4 (SDA) / A5 (SCL)
      if (sda === this.netOf(this.mcuId, 'A4') && scl === this.netOf(this.mcuId, 'A5')) devs.set(dev.addr, dev);
    }
    let cur: SSD1306 | undefined;
    twi.eventHandler = {
      start: () => twi.completeStart(),
      stop: () => { cur = undefined; twi.completeStop(); },
      connectToSlave: (addr: number, write: boolean) => {
        cur = write ? devs.get(addr) : undefined;
        if (cur) cur.start();
        twi.completeConnect(Boolean(cur));
      },
      writeByte: (b: number) => { cur?.write(b); twi.completeWrite(Boolean(cur)); },
      readByte: () => twi.completeRead(0xff),
    };
  }

  // -- inputs -------------------------------------------------------------
  input(part: string, control: string, value: unknown) {
    const p = this.parts.get(part);
    if (!p) throw new Error(`no part ${part}`);
    if (p.type === 'wokwi-pushbutton' && control === 'pressed') {
      if (value) this.pressed.add(part); else this.pressed.delete(part);
      this.rebuild();
    } else if (p.type === 'wokwi-potentiometer' && control === 'value') {
      this.pots.set(part, Math.min(1, Math.max(0, Number(value))));
    } else {
      throw new Error(`${p.type} has no input ${control}`);
    }
    this.evaluate();
  }

  serialWrite(text: string) {
    for (const ch of Buffer.from(text, 'utf8')) this.rxQueue.push(ch);
    this.feedRx();
  }

  private feedRx() {
    if (this.rxQueue.length && this.mcu.usart.writeByte(this.rxQueue[0])) this.rxQueue.shift();
  }

  // -- running and frames ---------------------------------------------------
  get tSim() { return this.mcu.cpu.cycles / FREQ; }

  runFor(seconds: number) {
    this.mcu.runTo(this.mcu.cpu.cycles + Math.round(seconds * FREQ));
  }

  frame(state: Frame['state'] = 'running', pins = false): Frame {
    const now = this.mcu.cpu.cycles;
    const span = Math.max(1, now - this.frameStart);
    const leds: Record<string, number> = {};
    for (const led of this.leds) {
      const acc = led.acc + (led.on ? now - Math.max(led.since, this.frameStart) : 0);
      leds[led.id] = Math.round((acc / span) * 1000) / 1000;
      led.acc = 0;
    }
    const servos: Record<string, number> = {};
    for (const s of this.servos) {
      // Arduino Servo library defaults: 544 us = 0 deg, 2400 us = 180 deg
      if (s.pulseUs !== null) servos[s.id] = Math.round(Math.min(180, Math.max(0, ((s.pulseUs - 544) / (2400 - 544)) * 180)) * 10) / 10;
    }
    const displays: Frame['displays'] = {};
    for (const [id, d] of this.oleds) {
      if (!d.dirty) continue;
      d.dirty = false;
      displays[id] = { w: d.w, h: d.h, format: '1bit', data_b64: Buffer.from(d.frame()).toString('base64') };
    }
    const f: Frame = {
      frame: ++this.frameNo, t_sim: this.tSim, state, leds, servos, displays, serial: this.serialOut,
    };
    if (pins) {
      f.pins = {};
      for (const p of Object.keys(PINS)) f.pins[p] = this.mcu.state(p) === PinState.High ? 1 : 0;
    }
    this.serialOut = '';
    this.frameStart = now;
    return f;
  }

  oled(id: string) { return this.oleds.get(id); }
}

export { endpoint };
