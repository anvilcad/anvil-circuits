// Arduino Uno (ATmega328P at 16 MHz) on avr8js.
//
// avr8js is the open-source (MIT) AVR core that Wokwi itself runs. Phase 1
// measured it at 2.7x realtime on archserver for a blink sketch, with pin
// edges identical to simavr.

import {
  CPU, avrInstruction, AVRTimer, timer0Config, timer1Config, timer2Config,
  AVRIOPort, portBConfig, portCConfig, portDConfig, AVRUSART, usart0Config,
  AVRADC, adcConfig, AVRTWI, twiConfig, AVRSPI, spiConfig, AVRClock, clockConfig,
  AVREEPROM, EEPROMMemoryBackend, eepromConfig, PinState,
} from 'avr8js';

export const FREQ = 16e6;
export const VCC = 5;

type PortName = 'B' | 'C' | 'D';
export type McuPin = { port: PortName; bit: number; adc?: number };

// Arduino pin names (wokwi-arduino-uno pinInfo) -> port/bit
export const PINS: Record<string, McuPin> = {};
for (let i = 0; i < 8; i++) PINS[String(i)] = { port: 'D', bit: i };
for (let i = 8; i < 14; i++) PINS[String(i)] = { port: 'B', bit: i - 8 };
for (let i = 0; i < 6; i++) PINS[`A${i}`] = { port: 'C', bit: i, adc: i };

export const RAILS: Record<string, number> = { '5V': 5, '3.3V': 3.3, 'VIN': 5, 'IOREF': 5, 'GND.1': 0 };

import type { Board, I2CDevice, PinMode } from './board.ts';

export function loadHex(hex: string, size = 0x8000): Uint16Array {
  const prog = new Uint16Array(size / 2);
  const bytes = new Uint8Array(prog.buffer);
  let base = 0;
  for (const line of hex.split('\n')) {
    if (line[0] !== ':') continue;
    const n = parseInt(line.substr(1, 2), 16);
    const addr = parseInt(line.substr(3, 4), 16);
    const type = parseInt(line.substr(7, 2), 16);
    if (type === 0x02) base = parseInt(line.substr(9, 4), 16) << 4;
    if (type === 0x04) base = parseInt(line.substr(9, 4), 16) << 16;
    if (type !== 0) continue;
    for (let i = 0; i < n; i++) bytes[base + addr + i] = parseInt(line.substr(9 + i * 2, 2), 16);
  }
  return prog;
}

export class Uno implements Board {
  readonly vcc = VCC;
  readonly rails = RAILS;
  readonly pins = Object.keys(PINS);
  readonly i2c = { sda: 'A4', scl: 'A5' };
  private rxQueue: number[] = [];
  cpu: CPU;
  ports: Record<PortName, AVRIOPort>;
  usart: AVRUSART;
  adc: AVRADC;
  twi: AVRTWI;
  spi: AVRSPI;
  timers: AVRTimer[];

  constructor(hex: string) {
    this.cpu = new CPU(loadHex(hex));
    this.timers = [timer0Config, timer1Config, timer2Config].map((c) => new AVRTimer(this.cpu, c));
    this.ports = {
      B: new AVRIOPort(this.cpu, portBConfig),
      C: new AVRIOPort(this.cpu, portCConfig),
      D: new AVRIOPort(this.cpu, portDConfig),
    };
    this.usart = new AVRUSART(this.cpu, usart0Config, FREQ);
    this.adc = new AVRADC(this.cpu, adcConfig);
    this.twi = new AVRTWI(this.cpu, twiConfig, FREQ);
    this.spi = new AVRSPI(this.cpu, spiConfig, FREQ);
    new AVRClock(this.cpu, FREQ, clockConfig);
    new AVREEPROM(this.cpu, new EEPROMMemoryBackend(1024), eepromConfig);
  }

  // Run until cpu.cycles reaches `until`.
  // Program-counter sampling for a line trace: every `sampleEvery` cycles the current
  // PC (a word address) is counted. Measured cost at 64 cycles: about 1 %; with
  // sampling off the check never fires (nextSample = Infinity).
  sampleEvery = 0;
  private nextSample = Infinity;
  pcHits = new Map<number, number>();

  setSampling(every: number) {
    this.sampleEvery = every > 0 ? every : 0;
    this.nextSample = this.sampleEvery ? this.cpu.cycles + this.sampleEvery : Infinity;
  }

  takeSamples(): Record<string, number> {
    const out: Record<string, number> = {};
    for (const [pc, n] of this.pcHits) out[pc] = n;
    this.pcHits.clear();
    return out;
  }

  runTo(until: number) {
    const cpu = this.cpu;
    while (cpu.cycles < until) {
      avrInstruction(cpu);
      cpu.tick();
      if (cpu.cycles >= this.nextSample) {
        this.pcHits.set(cpu.pc, (this.pcHits.get(cpu.pc) ?? 0) + 1);
        this.nextSample = cpu.cycles + this.sampleEvery;
      }
    }
  }

  // Global variables by data-space address (as avr-nm prints, minus 0x800000)
  readData(addr: number, size: number): number[] {
    return Array.from(this.cpu.data.subarray(addr, addr + size));
  }

  get tSim() { return this.cpu.cycles / FREQ; }

  runFor(seconds: number) { this.runUntil(this.tSim + seconds); }

  runUntil(t: number) {
    // Round UP: rounding to nearest left the core one cycle short of a target that
    // fell in the first half of a cycle, and the caller's loop (tSim < end) then spun
    // forever without the core advancing (found 2026-11-24, hung the Uno tests).
    const target = Math.ceil(t * FREQ - 1e-6);
    if (target > this.cpu.cycles) this.runTo(target);
  }

  state(name: string): PinState | undefined {
    const p = PINS[name];
    return p ? this.ports[p.port].pinState(p.bit) : undefined;
  }

  mode(name: string): PinMode | undefined {
    const st = this.state(name);
    if (st === undefined) return undefined;
    return st === PinState.High ? 'high' : st === PinState.Low ? 'low'
      : st === PinState.InputPullUp ? 'pullup' : 'input';
  }

  onPinChange(cb: () => void) { for (const port of Object.values(this.ports)) port.addListener(cb); }

  onSerial(cb: (text: string) => void) {
    this.usart.onByteTransmit = (b) => cb(String.fromCharCode(b));
    this.usart.onRxComplete = () => this.feedRx();
  }

  serialWrite(bytes: number[]) { this.rxQueue.push(...bytes); this.feedRx(); }

  private feedRx() {
    if (this.rxQueue.length && this.usart.writeByte(this.rxQueue[0])) this.rxQueue.shift();
  }

  attachI2C(devs: Map<number, I2CDevice>) {
    const twi = this.twi;
    let cur: I2CDevice | undefined;
    twi.eventHandler = {
      start: () => twi.completeStart(),
      stop: () => { cur = undefined; twi.completeStop(); },
      connectToSlave: (addr: number, write: boolean) => {
        cur = devs.get(addr);
        if (cur && write) cur.start();
        twi.completeConnect(Boolean(cur));
      },
      writeByte: (b: number) => { cur?.write(b); twi.completeWrite(Boolean(cur)); },
      readByte: () => twi.completeRead(cur?.read ? cur.read() : 0xff),
    };
  }

  // Drive an input pin from outside (button, sensor) and set the ADC voltage.
  input(name: string, level: boolean, volts?: number) {
    const p = PINS[name];
    if (!p) return;
    this.ports[p.port].setPin(p.bit, level);
    if (p.adc !== undefined) this.adc.channelValues[p.adc] = volts ?? (level ? VCC : 0);
  }
}

export { PinState };
