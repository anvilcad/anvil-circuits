// ESP32 DevKit on lcgamboa's QEMU fork (backends/esp32), via esp32-host.
//
// Unlike avr8js and rp2040js this core is a separate process with its own
// clock, so the board is "async": QEMU runs freely, pin changes arrive as
// events stamped with QEMU virtual time, and tSim is the latest stamp (a
// heartbeat every 10 ms keeps it moving while pins are idle). runFor() cannot
// step it; the runtime just keeps emitting frames while it runs.
//
// Firmware: stock MicroPython for ESP32 plus the user's main.py pasted into
// the REPL on UART0, like the Pico. Pin names: GPIO0..GPIO39.
// v1 gaps, stated: no Wi-Fi, no SPI parts, I2C reads return 0xFF (write-only
// devices such as the SSD1306 work), LEDC PWM duty is not reported.
// Internal pull resistors: the fork does not apply them, so esp32-host reports
// the IO_MUX pull bits and we model them, about 10 ms after the firmware sets
// them. On RTC-capable pins (0, 2, 4, 12-15, 25-27, 32-39) ESP-IDF sets pulls
// through RTC_IO registers the fork does not expose, so those pins float.

import { spawn, type ChildProcess } from 'node:child_process';
import { createInterface } from 'node:readline';
import { writeFileSync, mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import type { Board, I2CDevice, PinMode } from './board.ts';

export const VCC = 3.3;
const ADC1: Record<number, number> = { 36: 0, 37: 1, 38: 2, 39: 3, 32: 4, 33: 5, 34: 6, 35: 7 };
// GPIO 6-11 drive the SPI flash; 34-39 are input-only; 20, 24, 28-31 do not exist
const GPIOS = [0, 1, 2, 3, 4, 5, 12, 13, 14, 15, 16, 17, 18, 19, 21, 22, 23, 25, 26, 27, 32, 33, 34, 35, 36, 39];

export type Esp32Options = { host: string; rom: string; flashApp: Uint8Array; emuMemory?: string };

export class Esp32 implements Board {
  readonly async = true;
  readonly vcc = VCC;
  readonly rails: Record<string, number> = { '3V3': 3.3, '5V': 5, VIN: 5, 'GND.1': 0 };
  readonly pins = GPIOS.map((g) => `GPIO${g}`);
  readonly i2c = { sda: 'GPIO21', scl: 'GPIO22' };
  tSim = 0;
  private proc: ChildProcess;
  private level = new Map<number, number>();
  private out = new Map<number, boolean>();
  private pulls = new Map<number, 'up' | 'down' | null>();
  private pinCb: () => void = () => {};
  private serialCb: (t: string) => void = () => {};
  private devs = new Map<number, I2CDevice>();
  exited: Promise<number>;

  constructor(opt: Esp32Options) {
    const dir = mkdtempSync(join(tmpdir(), 'ac-esp32-'));
    const flash = new Uint8Array(4 << 20).fill(0xff);
    flash.set(opt.flashApp, 0x1000); // ESP32 second-stage bootloader offset
    writeFileSync(join(dir, 'flash.bin'), flash);
    const args = ['-nographic', '-machine', 'esp32-picsimlab', '-m', '4M', '-L', opt.rom,
      '-drive', `file=${join(dir, 'flash.bin')},if=mtd,format=raw`, '-serial', 'stdio', '-monitor', 'none'];
    const cmd = opt.emuMemory
      ? ['systemd-run', '--user', '--scope', '--quiet', '--collect', '-p', `MemoryMax=${opt.emuMemory}`,
         '-p', 'MemorySwapMax=0', '--', opt.host, ...args]
      : [opt.host, ...args];
    this.proc = spawn(cmd[0], cmd.slice(1), { stdio: ['pipe', 'pipe', 'pipe', 'pipe', 'pipe'] });
    this.exited = new Promise((res) => this.proc.on('exit', (code) => res(code ?? -1)));
    this.proc.stdout!.on('data', (b: Buffer) => this.serialCb(b.toString('latin1')));
    const events = createInterface({ input: this.proc.stdio[3] as NodeJS.ReadableStream });
    events.on('line', (l) => this.onEvent(l));
  }

  private cmd(line: string) { (this.proc.stdio[4] as NodeJS.WritableStream).write(line + '\n'); }

  private onEvent(line: string) {
    const f = line.split(' ');
    const t = (n: string) => { const v = Number(n) / 1e9; if (v > this.tSim) this.tSim = v; };
    switch (f[0]) {
      case 'T': t(f[1]); break;
      case 'P': t(f[3]); this.level.set(Number(f[1]), Number(f[2])); this.pinCb(); break;
      case 'D': this.out.set(Number(f[1]), f[2] === '1'); this.pinCb(); break;
      case 'U': this.pulls.set(Number(f[1]), f[2] === '1' ? 'up' : f[3] === '1' ? 'down' : null); this.pinCb(); break;
      case 'S': t(f[2]); this.devs.get(Number(f[1]))?.start(); break;
      case 'W': t(f[3]); this.devs.get(Number(f[1]))?.write(Number(f[2])); break;
    }
  }

  runFor(_seconds: number) { throw new Error('ESP32 runs in real time in QEMU; it cannot be stepped'); }

  runUntil(_t: number) { throw new Error('esp32 cannot lockstep; see EMULATOR_TIMING.md'); }

  mode(pin: string): PinMode | undefined {
    const g = Number(pin.replace('GPIO', ''));
    if (!GPIOS.includes(g)) return undefined;
    if (this.out.get(g)) return this.level.get(g) ? 'high' : 'low';
    const p = this.pulls.get(g);
    return p === 'up' ? 'pullup' : p === 'down' ? 'pulldown' : 'input';
  }

  input(pin: string, level: boolean, volts?: number) {
    const g = Number(pin.replace('GPIO', ''));
    this.cmd(`S ${g} ${level ? 1 : 0}`);
    if (g in ADC1) {
      const v = volts ?? (level ? VCC : 0);
      this.cmd(`A ${ADC1[g]} ${Math.round(Math.min(1, Math.max(0, v / VCC)) * 4095)}`);
    }
  }

  onPinChange(cb: () => void) { this.pinCb = cb; }
  onSerial(cb: (text: string) => void) { this.serialCb = cb; }
  serialWrite(bytes: number[]) { this.proc.stdin!.write(Buffer.from(bytes)); }

  attachI2C(devs: Map<number, I2CDevice>) {
    this.devs = devs;
    for (const a of devs.keys()) this.cmd(`I ${a}`);
  }

  stop() { try { this.cmd('Q'); } catch { /* already gone */ } this.proc.kill(); }
}
