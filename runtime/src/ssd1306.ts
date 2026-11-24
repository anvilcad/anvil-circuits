// SSD1306 128x64 OLED, I2C side only (address 0x3C, or 0x3D via attrs).
//
// Models what Adafruit_SSD1306 and U8g2 actually use: the control byte
// (0x00 commands, 0x40 data), horizontal/vertical addressing with column and
// page windows (0x20/0x21/0x22), page addressing (0xB0-0xB7, 0x00-0x1F),
// display on/off and inversion. Contrast, scrolling and charge pump commands
// are accepted and ignored; they do not change pixels.

const ARGS: Record<number, number> = {
  0x20: 1, 0x21: 2, 0x22: 2, 0x81: 1, 0x8d: 1, 0xa8: 1, 0xd3: 1, 0xd5: 1, 0xd9: 1,
  0xda: 1, 0xdb: 1, 0x26: 6, 0x27: 6, 0x29: 5, 0x2a: 5, 0xa3: 2,
};

export class SSD1306 {
  readonly w = 128;
  readonly h = 64;
  ram = new Uint8Array(128 * 8); // GDDRAM: 8 pages x 128 columns, LSB = top row
  on = false;
  inverted = false;
  dirty = true;
  private mode = 2; // 0 horizontal, 1 vertical, 2 page
  private col = 0; private page = 0;
  private c0 = 0; private c1 = 127; private p0 = 0; private p1 = 7;
  private ctrl: number | null = null;
  private cmd: number[] = [];

  addr: number;

  constructor(addr = 0x3c) { this.addr = addr; }

  start() { this.ctrl = null; }

  write(b: number) {
    if (this.ctrl === null) { this.ctrl = b; return; }
    if (this.ctrl & 0x40) this.data(b);
    else this.command(b);
    // Co bit clear: the rest of the transfer stays in this mode
    if (this.ctrl & 0x80) this.ctrl = null;
  }

  private command(b: number) {
    this.cmd.push(b);
    const op = this.cmd[0];
    if (this.cmd.length - 1 < (ARGS[op] ?? 0)) return;
    const a = this.cmd.slice(1);
    this.cmd = [];
    if (op === 0x20) this.mode = a[0] & 3;
    else if (op === 0x21) { this.c0 = a[0] & 127; this.c1 = a[1] & 127; this.col = this.c0; }
    else if (op === 0x22) { this.p0 = a[0] & 7; this.p1 = a[1] & 7; this.page = this.p0; }
    else if (op >= 0xb0 && op <= 0xb7) this.page = op & 7;
    else if (op <= 0x0f) this.col = (this.col & 0xf0) | op;
    else if (op >= 0x10 && op <= 0x1f) this.col = (this.col & 0x0f) | ((op & 0x0f) << 4);
    else if (op === 0xaf) { this.on = true; this.dirty = true; }
    else if (op === 0xae) { this.on = false; this.dirty = true; }
    else if (op === 0xa6 || op === 0xa7) { this.inverted = op === 0xa7; this.dirty = true; }
  }

  private data(b: number) {
    this.ram[this.page * 128 + this.col] = b;
    this.dirty = true;
    if (this.mode === 0) {
      if (++this.col > this.c1) { this.col = this.c0; if (++this.page > this.p1) this.page = this.p0; }
    } else if (this.mode === 1) {
      if (++this.page > this.p1) { this.page = this.p0; if (++this.col > this.c1) this.col = this.c0; }
    } else {
      this.col = Math.min(this.col + 1, 127);
    }
  }

  // Row-major, MSB-first, 1 bit per pixel; what the app draws.
  frame(): Uint8Array {
    const out = new Uint8Array((this.w * this.h) / 8);
    if (!this.on) return out;
    for (let y = 0; y < 64; y++) {
      for (let x = 0; x < 128; x++) {
        let px = (this.ram[(y >> 3) * 128 + x] >> (y & 7)) & 1;
        if (this.inverted) px ^= 1;
        if (px) out[(y * 128 + x) >> 3] |= 0x80 >> (x & 7);
      }
    }
    return out;
  }

  pixel(x: number, y: number): number {
    return (this.ram[(y >> 3) * 128 + x] >> (y & 7)) & 1;
  }
}
