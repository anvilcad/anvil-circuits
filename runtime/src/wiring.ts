// Wiring diagram (the Run stage's breadboard) and its nets.
//
// The shape follows Wokwi's diagram.json, with ids on wires so they can be
// deleted one by one. Pin names are the wokwi-elements pinInfo names, so the
// app can draw parts with those elements and hand us the same endpoints.
// Nets here are purely topological; which net is high or low is decided by
// the simulation from MCU drivers, rails and closed switches.

export type Part = {
  id: string;
  type: string; // wokwi-elements tag, e.g. "wokwi-led"
  x?: number;
  y?: number;
  rotate?: number;
  attrs?: Record<string, string | number | boolean>;
};

export type Wire = { id: string; from: string; to: string; color?: string };

export type Wiring = { name?: string; board?: string; parts: Part[]; wires: Wire[] };

export type Endpoint = { part: string; pin: string };

export function endpoint(s: string): Endpoint {
  // circuitsd normalises wires before they get here; this guards direct callers.
  if (typeof s !== 'string') throw new Error(`bad endpoint ${JSON.stringify(s)}: want "part:pin"`);
  const i = s.indexOf(':');
  if (i < 1) throw new Error(`bad endpoint ${JSON.stringify(s)}: want "part:pin"`);
  return { part: s.slice(0, i), pin: s.slice(i + 1) };
}

export const key = (e: Endpoint) => `${e.part}:${e.pin}`;

// Pins that are the same conductor inside a part (Arduino's three GNDs, a
// pushbutton's two legs per side). Joined before wires are applied.
export const INTERNAL: Record<string, string[][]> = {
  'wokwi-arduino-uno': [['GND.1', 'GND.2', 'GND.3'], ['A4', 'A4.2'], ['A5', 'A5.2']],
  'wokwi-arduino-nano': [['GND.1', 'GND.2', 'GND.3'], ['5V', '5V.2'], ['11', '11.2'], ['12', '12.2'],
    ['13', '13.2'], ['RESET', 'RESET.2', 'RESET.3']],
  'wokwi-pushbutton': [['1.l', '1.r'], ['2.l', '2.r']],
};

export class Nets {
  private parent = new Map<string, string>();

  find(a: string): string {
    if (!this.parent.has(a)) this.parent.set(a, a);
    let r = a;
    while (this.parent.get(r) !== r) r = this.parent.get(r)!;
    let c = a;
    while (this.parent.get(c) !== r) {
      const n = this.parent.get(c)!;
      this.parent.set(c, r);
      c = n;
    }
    return r;
  }

  union(a: string, b: string) {
    const ra = this.find(a), rb = this.find(b);
    if (ra !== rb) this.parent.set(ra, rb);
  }

  members(): Map<string, string[]> {
    const m = new Map<string, string[]>();
    for (const k of this.parent.keys()) {
      const r = this.find(k);
      if (!m.has(r)) m.set(r, []);
      m.get(r)!.push(k);
    }
    return m;
  }
}

// switches: extra joins in force right now (pressed buttons)
export function buildNets(w: Wiring, switches: [string, string][] = []): Nets {
  const nets = new Nets();
  const parts = new Map(w.parts.map((p) => [p.id, p]));
  for (const p of w.parts) {
    for (const group of INTERNAL[p.type] ?? []) {
      for (const pin of group) nets.union(`${p.id}:${group[0]}`, `${p.id}:${pin}`);
    }
  }
  for (const wire of w.wires) {
    const a = endpoint(wire.from), b = endpoint(wire.to);
    for (const e of [a, b]) {
      if (!parts.has(e.part)) throw new Error(`wire ${wire.id}: no part ${e.part}`);
    }
    nets.union(key(a), key(b));
  }
  for (const [a, b] of switches) nets.union(a, b);
  return nets;
}
