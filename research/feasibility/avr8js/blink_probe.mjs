// Run the same Uno blink .hex in avr8js (MIT, Wokwi's open AVR core) in Node.
// Logs PB5 edges and USART output; reports speed vs real time.
import { readFileSync } from 'node:fs';
import { CPU, avrInstruction, AVRTimer, timer0Config, AVRIOPort, portBConfig,
         AVRUSART, usart0Config, PinState } from 'avr8js';

function loadHex(src, target) {
  for (const line of src.split('\n')) {
    if (line[0] !== ':' || line.substr(7, 2) !== '00') continue;
    const n = parseInt(line.substr(1, 2), 16), addr = parseInt(line.substr(3, 4), 16);
    for (let i = 0; i < n; i++) target[addr + i] = parseInt(line.substr(9 + i * 2, 2), 16);
  }
}
const prog = new Uint16Array(0x8000 / 2);
loadHex(readFileSync(process.argv[2], 'utf8'), new Uint8Array(prog.buffer));
const cpu = new CPU(prog);
new AVRTimer(cpu, timer0Config);
const portB = new AVRIOPort(cpu, portBConfig);
const usart = new AVRUSART(cpu, usart0Config, 16e6);
let edges = 0, last = null, buf = '';
portB.addListener(() => {
  const s = portB.pinState(5) === PinState.High;
  if (s !== last) { if (edges < 6) console.log(`PB5=${+s} at t=${(cpu.cycles / 16e6).toFixed(6)} s`); edges++; last = s; }
});
usart.onByteTransmit = (b) => { const c = String.fromCharCode(b); if (c === '\n') { if (edges < 6) console.log('uart:', buf.trim()); buf = ''; } else buf += c; };
const secs = +(process.argv[3] || 5), end = secs * 16e6, t0 = performance.now();
while (cpu.cycles < end) { avrInstruction(cpu); cpu.tick(); }
const wall = (performance.now() - t0) / 1000;
console.log(`edges=${edges} over ${secs} sim-s, wall ${wall.toFixed(3)} s, realtime x${(secs / wall).toFixed(1)}`);
