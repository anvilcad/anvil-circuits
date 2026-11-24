// What the simulation needs from a board, whatever the chip.
// Time is in simulated seconds; pins use the board element's pin names.

export type PinMode = 'high' | 'low' | 'input' | 'pullup' | 'pulldown';

export type I2CDevice = { addr: number; start(): void; write(b: number): void; read?(): number };

export interface Board {
  // async boards (ESP32 in QEMU) run on their own clock and cannot be stepped
  readonly async?: boolean;
  stop?(): void;
  readonly vcc: number;                       // logic level (5 for Uno, 3.3 for Pico)
  readonly rails: Record<string, number>;     // pin name -> fixed volts (power pins)
  readonly pins: string[];                    // GPIO pin names
  readonly i2c: { sda: string; scl: string } | null;  // hardware I2C pins
  readonly tSim: number;
  runFor(seconds: number): void;
  // Run until an ABSOLUTE simulated time. Lockstep callers use this so an
  // instruction's overshoot past one target is absorbed by the next.
  runUntil(t: number): void;
  mode(pin: string): PinMode | undefined;
  input(pin: string, level: boolean, volts?: number): void;
  onPinChange(cb: () => void): void;
  onSerial(cb: (text: string) => void): void;
  serialWrite(bytes: number[]): void;
  attachI2C(devices: Map<number, I2CDevice>): void;
}
