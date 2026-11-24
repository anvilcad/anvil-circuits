// Board runtime process: JSON lines on stdin (commands from circuitsd) and
// stdout (events). stderr is for diagnostics only.
//
// Commands: load {wiring, hex | uf2_b64, script?} | start {speed?} | pause | reset | step {seconds}
//           input {part, control, value} | serial {text} | pins {on} | quit
// Events:   loaded | frame {...Frame, realtime_factor} | error {message} | exited
//
// Pacing: a frame every 33 ms of wall time (about 30 Hz). Each tick runs
// speed x 33 ms of simulated time, but stops after 25 ms of wall time so the
// process keeps responding; when the CPU cannot keep up, realtime_factor in
// the frame drops below the requested speed instead of frames piling up.

import { createInterface } from 'node:readline';
import { Simulation } from './sim.ts';
import type { Wiring } from './wiring.ts';

const TICK_MS = 33;
const BUDGET_MS = 25;

let sim: Simulation | null = null;
let loaded: { wiring: Wiring; image: string | Uint8Array; script: string | null } | null = null;
let running = false;
let speed = 1;
let pins = false;
let timer: NodeJS.Timeout | null = null;

const emit = (ev: string, data: Record<string, unknown> = {}) =>
  process.stdout.write(JSON.stringify({ ev, ...data }) + '\n');

function tick() {
  if (!sim || !running) return;
  const t0 = performance.now();
  const simStart = sim.tSim;
  const target = simStart + (speed * TICK_MS) / 1000;
  try {
    // run in 1 ms slices so the wall-clock budget is checked often
    while (sim.tSim < target && performance.now() - t0 < BUDGET_MS) {
      sim.runFor(Math.min(0.001, target - sim.tSim));
    }
  } catch (e) {
    running = false;
    emit('frame', { ...sim.frame('crashed', pins), reason: String(e) });
    return;
  }
  const wall = (performance.now() - t0) / 1000;
  const f = sim.frame('running', pins);
  emit('frame', { ...f, realtime_factor: Math.round(((sim.tSim - simStart) / Math.max(wall, TICK_MS / 1000)) * 100) / 100 });
}

function setRunning(on: boolean) {
  running = on;
  if (on && !timer) timer = setInterval(tick, TICK_MS);
  if (!on && timer) { clearInterval(timer); timer = null; }
}

function handle(cmd: Record<string, any>) {
  switch (cmd.op) {
    case 'load':
      // AVR: hex (Intel HEX text). RP2040: uf2_b64 plus an optional MicroPython script.
      loaded = { wiring: cmd.wiring, image: cmd.hex ?? Buffer.from(cmd.uf2_b64, 'base64'),
                 script: cmd.script ?? null };
      sim = new Simulation(loaded.wiring, loaded.image, loaded.script);
      setRunning(false);
      emit('loaded', { board: sim.mcuId });
      break;
    case 'start':
      if (!sim) throw new Error('nothing loaded');
      speed = Number(cmd.speed ?? speed);
      setRunning(true);
      break;
    case 'pause':
      setRunning(false);
      if (sim) emit('frame', sim.frame('paused', pins));
      break;
    case 'reset':
      if (!loaded) throw new Error('nothing loaded');
      sim = new Simulation(loaded.wiring, loaded.image, loaded.script);
      if (!running) emit('frame', sim.frame('paused', pins));
      break;
    case 'step':
      if (!sim) throw new Error('nothing loaded');
      sim.runFor(Number(cmd.seconds));
      emit('frame', sim.frame(running ? 'running' : 'paused', pins));
      break;
    case 'input':
      sim?.input(cmd.part, cmd.control, cmd.value);
      break;
    case 'serial':
      sim?.serialWrite(String(cmd.text));
      break;
    case 'pins':
      pins = Boolean(cmd.on);
      break;
    case 'quit':
      setRunning(false);
      emit('exited');
      process.exit(0);
    default:
      throw new Error(`unknown op ${JSON.stringify(cmd.op)}`);
  }
}

const rl = createInterface({ input: process.stdin });
rl.on('line', (line) => {
  if (!line.trim()) return;
  try {
    handle(JSON.parse(line));
  } catch (e) {
    emit('error', { message: e instanceof Error ? e.message : String(e) });
  }
});
rl.on('close', () => process.exit(0));
