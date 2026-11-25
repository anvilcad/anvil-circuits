// Raspberry Pi Pico (RP2040 at 125 MHz) on rp2040js, Wokwi's open-source (MIT)
// RP2040 core. Firmware comes as a UF2; MicroPython images work as shipped.
//
// We step the core ourselves (as rp2040js's own Simulator.execute does) so the
// simulation advances by exact amounts of simulated time, like the Uno board.
// Serial is the USB CDC port, which is MicroPython's REPL on the Pico.
// Pin names follow the Pico pinout (GP0..GP28, GND.n, 3V3, VBUS, VSYS);
// wokwi-elements has no Pico drawing, so the app draws this board itself.

import { RP2040, USBCDC, GPIOPinState, Simulator, ConsoleLogger, LogLevel } from 'rp2040js';
import { decodeBlock } from 'uf2';
import { bootromB1 } from './rp2040/bootrom.ts';
import type { Board, I2CDevice, PinMode } from './board.ts';

const FLASH_START = 0x10000000;
const CYCLE_NS = 1e9 / 125e6;
export const VCC = 3.3;

// GP23/24/29 are not on the header (SMPS mode, VBUS sense, VSYS/3 ADC); GP25 is the onboard LED.
export const PINS: string[] = [...Array.from({ length: 23 }, (_, i) => `GP${i}`), 'GP25', 'GP26', 'GP27', 'GP28'];
// GP26-28 are ADC0-2
const ADC: Record<string, number> = { GP26: 0, GP27: 1, GP28: 2 };

export class Pico implements Board {
  readonly vcc = VCC;
  readonly rails: Record<string, number> = { '3V3': 3.3, VBUS: 5, VSYS: 5, 'GND.1': 0 };
  readonly pins = PINS;
  readonly i2c = { sda: 'GP4', scl: 'GP5' }; // I2C0 default pins in MicroPython
  // Simulator only to get its (unexported) SimulationClock and a wired RP2040;
  // its own setTimeout-driven execute() loop is never started.
  private sim = new Simulator();
  clock = this.sim.clock;
  mcu: RP2040;
  cdc: USBCDC;
  private serialCb: (t: string) => void = () => {};
  private rx: number[] = [];
  private connected = false;

  // replKick: MicroPython needs a CR after USB enumeration to print its first prompt
  // (which is when the script is pasted). An Arduino sketch would read it as input.
  constructor(uf2: Uint8Array, replKick = true) {
    this.mcu = this.sim.rp2040;
    // rp2040js logs every USB transfer at debug level; that floods stdout (our
    // protocol channel) and cut the speed by about 4x in a first test.
    this.mcu.logger = new ConsoleLogger(LogLevel.Error);
    this.mcu.loadBootrom(bootromB1);
    for (let off = 0; off + 512 <= uf2.length; off += 512) {
      const { flashAddress, payload } = decodeBlock(uf2.subarray(off, off + 512));
      this.mcu.flash.set(payload, flashAddress - FLASH_START);
    }
    this.mcu.core.PC = 0x10000000;
    this.cdc = new USBCDC(this.mcu.usbCtrl);
    this.cdc.onDeviceConnected = () => {
      this.connected = true;
      if (replKick) this.cdc.sendSerialByte(13);
      this.flushRx();
    };
    this.cdc.onSerialData = (buf) => this.serialCb(Buffer.from(buf).toString('latin1'));
  }

  get tSim() { return this.clock.nanos / 1e9; }

  runFor(seconds: number) { this.runUntil(this.tSim + seconds); }

  runUntil(t: number) {
    const end = t * 1e9;
    const { mcu, clock } = this;
    while (clock.nanos < end) {
      if (mcu.core.waiting) {
        clock.tick(Math.min(clock.nanosToNextAlarm, end - clock.nanos));
      } else {
        clock.tick(mcu.core.executeInstruction() * CYCLE_NS);
      }
    }
  }

  mode(pin: string): PinMode | undefined {
    const n = Number(pin.slice(2));
    if (!pin.startsWith('GP') || !(n in this.mcu.gpio)) return undefined;
    switch (this.mcu.gpio[n].value) {
      case GPIOPinState.High: return 'high';
      case GPIOPinState.Low: return 'low';
      case GPIOPinState.InputPullUp: return 'pullup';
      case GPIOPinState.InputPullDown: return 'pulldown';
      default: return 'input';
    }
  }

  input(pin: string, level: boolean, volts?: number) {
    const n = Number(pin.slice(2));
    if (!(n in this.mcu.gpio)) return;
    this.mcu.gpio[n].setInputValue(level);
    if (pin in ADC) {
      const v = volts ?? (level ? VCC : 0);
      this.mcu.adc.channelValues[ADC[pin]] = Math.round(Math.min(1, Math.max(0, v / VCC)) * 4095);
    }
  }

  onPinChange(cb: () => void) { for (const g of this.mcu.gpio) g.addListener(cb); }

  onSerial(cb: (text: string) => void) { this.serialCb = cb; }

  serialWrite(bytes: number[]) { this.rx.push(...bytes); this.flushRx(); }

  // bytes typed before USB enumeration finishes are held, not dropped
  private flushRx() { while (this.connected && this.rx.length) this.cdc.sendSerialByte(this.rx.shift()!); }

  attachI2C(devs: Map<number, I2CDevice>) {
    const i2c = this.mcu.i2c[0];
    let cur: I2CDevice | undefined;
    i2c.onStart = () => i2c.completeStart();
    i2c.onConnect = (addr, mode) => {
      cur = devs.get(addr);
      if (cur && mode === 0) cur.start();
      i2c.completeConnect(Boolean(cur));
    };
    i2c.onWriteByte = (b) => { cur?.write(b); i2c.completeWrite(Boolean(cur)); };
    i2c.onReadByte = () => i2c.completeRead(cur?.read ? cur.read() : 0xff);
    i2c.onStop = () => { cur = undefined; i2c.completeStop(); };
  }
}
