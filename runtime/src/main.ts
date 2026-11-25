// Board runtime process: JSON lines on stdin (commands from circuitsd) and
// stdout (events). stderr is for diagnostics only.
//
// Commands: load {wiring, hex | uf2_b64, script?} | start {speed?} | pause | reset | step {seconds}
//           input {part, control, value, at_s?} | serial {text} | pins {on} | stats | quit
//           pstep {seconds, sub?, pins, inputs?}  (lockstep; replies with event pstep)
// Events:   loaded | frame {...Frame, realtime_factor} | stats {t_sim, span_s, duty} | error {message} | exited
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
let loaded: { wiring: Wiring; image: string | Uint8Array; script: string | null; arduino: boolean } | null = null;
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
    // async boards (ESP32/QEMU) advance on their own; only frames are emitted
    while (!sim.async && sim.tSim < target && performance.now() - t0 < BUDGET_MS) {
      sim.runFor(Math.min(0.001, target - sim.tSim));
    }
  } catch (e) {
    running = false;
    emit('frame', { ...sim.frame('crashed', pins), reason: String(e) });
    return;
  }
  const wall = sim.async ? TICK_MS / 1000 : (performance.now() - t0) / 1000;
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
      sim?.stop();
      // AVR: hex (Intel HEX text). RP2040: uf2_b64, ESP32: bin_b64; both with an optional
      // MicroPython script.
      loaded = { wiring: cmd.wiring, image: cmd.hex ?? Buffer.from(cmd.uf2_b64 ?? cmd.bin_b64, 'base64'),
                 script: cmd.script ?? null, arduino: cmd.kind === 'arduino' };
      sim = new Simulation(loaded.wiring, loaded.image, loaded.script, loaded.arduino);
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
      sim?.stop();
      sim = new Simulation(loaded.wiring, loaded.image, loaded.script, loaded.arduino);
      if (!running) emit('frame', sim.frame('paused', pins));
      break;
    case 'step':
      if (!sim) throw new Error('nothing loaded');
      sim.runFor(Number(cmd.seconds));
      emit('frame', sim.frame(running ? 'running' : 'paused', pins));
      break;
    case 'input':
      if (cmd.at_s !== undefined && cmd.at_s !== null) sim?.schedule(Number(cmd.at_s), cmd.part, cmd.control, cmd.value);
      else sim?.input(cmd.part, cmd.control, cmd.value);
      break;
    case 'serial':
      sim?.serialWrite(String(cmd.text));
      break;
    case 'pstep':
      // lockstep for co-simulation: the caller owns the clock, so free-running stops
      if (!sim) throw new Error('nothing loaded');
      setRunning(false);
      {
        // trace / watch (CR-motion-3): the service resolves names to addresses
        const every = cmd.trace?.every ? Number(cmd.trace.every) : undefined;
        sim.traceStart(every);
        const r: any = cmd.sub
          ? sim.stepPinsSub(Number(cmd.seconds), Number(cmd.sub), cmd.pins ?? [], cmd.inputs ?? [])
          : { ...sim.stepPins(Number(cmd.seconds), cmd.pins ?? [], cmd.inputs ?? []), display: sim.display() };
        emit('pstep', { ...r, ...sim.traceEnd(every, cmd.watch ?? []) });
      }
      break;
    case 'stats':
      if (!sim) throw new Error('nothing loaded');
      emit('stats', sim.stats());
      break;
    case 'pins':
      pins = Boolean(cmd.on);
      break;
    case 'quit':
      setRunning(false);
      sim?.stop();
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
