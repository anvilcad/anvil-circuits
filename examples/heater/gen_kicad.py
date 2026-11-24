"""Generate the heater showcase's KiCad schematic from KiCad's own symbol library.

    python3 examples/heater/gen_kicad.py      (needs KiCad installed by scripts/tools.sh)

The circuit: an Arduino Nano on a 12 V carrier board. D9 drives an IRLZ44N
low-side switch through a 100 R gate resistor (10 k pull-down) that switches
a 47 R / 5 W heater resistor. A 10 k NTC against a 10 k resistor from +5 V
feeds A0. A status LED sits on D13. 12 V comes in on a screw terminal and also
feeds the Nano's VIN.

Why generated: the files must be real KiCad files (they open in KiCad and
pass ERC), but a hand-drawn schematic cannot be reviewed in a diff, and this
script can. Every pin gets a short wire stub ending in a net label or a power
symbol, so the drawing is a clean "label style" schematic, not a wire maze.
Symbols are copied verbatim from KiCad's library, with `extends` flattened,
because a schematic must embed complete symbol definitions.
"""

from __future__ import annotations

import math
import re
import sys
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "service" / "src"))

from anvil_circuits import sexpr  # noqa: E402
from anvil_circuits.kicad_sch import _read_lib, place  # noqa: E402
from anvil_circuits.paths import home  # noqa: E402

LIB = home() / "kicad" / "app" / "share" / "kicad" / "symbols"
NAME = "heater"
U = uuid.uuid5(uuid.NAMESPACE_URL, "anvil-circuits/examples/heater")


def uid(*parts: object) -> str:
    """Stable UUIDs so regenerating the file gives an identical diff."""
    return str(uuid.uuid5(U, "/".join(map(str, parts))))


# -- raw symbol blocks -------------------------------------------------------

def _block(text: str, start: int) -> str:
    """The balanced (...) starting at text[start], respecting quoted strings."""
    depth, i, q = 0, start, False
    while i < len(text):
        c = text[i]
        if q:
            if c == "\\":
                i += 1
            elif c == '"':
                q = False
        elif c == '"':
            q = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
        i += 1
    raise ValueError("unbalanced")


def _children(block: str) -> list[str]:
    """Top-level child blocks of a (symbol ...) block, as text."""
    out, i = [], block.index("(", 1)
    while True:
        j = block.find("(", i)
        if j < 0 or j >= len(block) - 1:
            return out
        b = _block(block, j)
        out.append(b)
        i = j + len(b)


def symbol_text(lib_id: str) -> str:
    """Flattened library symbol, renamed to lib_id as a schematic embeds it."""
    lib, name = lib_id.split(":")
    f = LIB / f"{lib}.kicad_symdir" / f"{name}.kicad_sym"
    text = f.read_text()
    blk = _block(text, text.index(f'(symbol "{name}"'))
    m = re.search(r'\(extends "([^"]+)"\)', blk)
    if m:
        parent = symbol_text(f"{lib}:{m.group(1)}")
        kids = _children(blk)
        own_props = {re.match(r'\(property "([^"]+)"', k).group(1): k
                     for k in kids if k.startswith("(property")}
        merged = []
        for k in _children(parent):
            pm = re.match(r'\(property "([^"]+)"', k)
            if pm and pm.group(1) in own_props:
                merged.append(own_props.pop(pm.group(1)))
            elif k.startswith(f'(symbol "{m.group(1)}_'):
                merged.append(k.replace(f'(symbol "{m.group(1)}_', f'(symbol "{name}_', 1))
            else:
                merged.append(k)
        merged += list(own_props.values())
        merged += [k for k in kids if not k.startswith(("(property", "(extends"))
                   and not any(k.split()[0] == x.split()[0] and not k.startswith("(symbol")
                               for x in merged)]
        blk = f'(symbol "{name}"\n' + "\n".join(merged) + "\n)"
    # the embedded copy is named lib:name; its sub-symbols keep the bare name
    return blk.replace(f'(symbol "{name}"', f'(symbol "{lib_id}"', 1)


# -- the circuit ---------------------------------------------------------------

# SPICE fields per ref (KiCad's Sim.* properties). The Nano and the screw
# terminal are excluded from simulation: anvil-circuits replaces them with
# sources (the MCU pins from the firmware run, 12 V on the terminal's net).
SIM: dict[str, dict[str, str]] = {
    "A1": {"exclude": "yes"},
    "J1": {"exclude": "yes"},
    "Q1": {"Sim.Library": "IRLZ44N.lib", "Sim.Name": "IRLZ44N", "Sim.Device": "SUBCKT",
           "Sim.Pins": "1=G 2=D 3=S"},
    "TH1": {"Sim.Device": "R", "Sim.Params": "r=10k", "Sim.Pins": "1=+ 2=-"},
    "D1": {"Sim.Device": "D", "Sim.Params": "is=1e-20 n=1.7 rs=10", "Sim.Pins": "1=K 2=A"},
}

# ref, lib_id, value, footprint, (x, y, angle), {pin number: net}
PARTS = [
    ("A1", "MCU_Module:Arduino_Nano_v3.x", "Arduino_Nano_v3.x", "Module:Arduino_Nano",
     (101.6, 101.6, 0), None),  # pins assigned by name below
    ("J1", "Connector:Screw_Terminal_01x02", "12V in",
     "TerminalBlock_Phoenix:TerminalBlock_Phoenix_MKDS-1,5-2-5.08_1x02_P5.08mm_Horizontal",
     (38.1, 63.5, 0), {"1": "+12V", "2": "GND"}),
    ("R1", "Device:R", "100", "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal",
     (157.48, 101.6, 90), {"1": "GATE_DRV", "2": "GATE"}),
    ("R2", "Device:R", "10k", "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal",
     (172.72, 116.84, 0), {"1": "GATE", "2": "GND"}),
    ("Q1", "Transistor_FET:IRLZ44N", "IRLZ44N", "Package_TO_SOT_THT:TO-220-3_Vertical",
     (190.5, 101.6, 0), {"1": "GATE", "2": "HEAT", "3": "GND"}),
    ("R5", "Device:R", "47", "Resistor_THT:R_Axial_Power_L25.0mm_W6.4mm_P30.48mm",
     (195.58, 76.2, 0), {"1": "+12V", "2": "HEAT"}),
    ("TH1", "Device:Thermistor_NTC", "10k B3950",
     "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal",
     (157.48, 63.5, 0), {"1": "+5V", "2": "NTC"}),
    ("R3", "Device:R", "10k", "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal",
     (157.48, 81.28, 0), {"1": "NTC", "2": "GND"}),
    ("R4", "Device:R", "1k", "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal",
     (157.48, 132.08, 90), {"1": "LED_DRV", "2": "LED_A"}),
    ("D1", "Device:LED", "red", "LED_THT:LED_D5.0mm", (175.26, 132.08, 180),
     {"2": "LED_A", "1": "GND"}),
    ("C1", "Device:C_Polarized", "100u", "Capacitor_THT:CP_Radial_D8.0mm_P3.50mm",
     (55.88, 63.5, 0), {"1": "+12V", "2": "GND"}),
]
NANO = {"D9": "GATE_DRV", "D13": "LED_DRV", "A0": "NTC", "VIN": "+12V", "+5V": "+5V",
        "GND": "GND"}
POWER = {"+12V", "+5V", "GND"}
FLAGS = [("+12V", (38.1, 45.72)), ("GND", (45.72, 45.72))]


def q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def label(net: str, xy: tuple[float, float], angle: float, k: str) -> str:
    x, y = xy
    return (f'\t(label {q(net)}\n\t\t(at {x:g} {y:g} {angle:g})\n'
            f'\t\t(effects (font (size 1.27 1.27)) (justify {"right" if angle == 180 else "left"}))\n'
            f'\t\t(uuid {q(uid("label", k))})\n\t)\n')


def wire(a: tuple[float, float], b: tuple[float, float], k: str) -> str:
    return (f'\t(wire\n\t\t(pts (xy {a[0]:g} {a[1]:g}) (xy {b[0]:g} {b[1]:g}))\n'
            f'\t\t(stroke (width 0) (type default))\n\t\t(uuid {q(uid("wire", k))})\n\t)\n')


def symbol_instance(ref: str, lib_id: str, value: str, fp: str, at: tuple[float, float, float],
                    pins: list[str], unit: int = 1) -> str:
    x, y, a = at
    sim = SIM.get(ref, {})
    desc = "5 W heater element" if ref == "R5" else ""
    props = [("Reference", ref, 0, -5.08), ("Value", value, 0, 5.08), ("Footprint", fp, 0, 0),
             ("Datasheet", "~", 0, 0), ("Description", desc, 0, 0)]
    props += [(k, v, 0, 0) for k, v in sim.items() if k.startswith("Sim.")]
    excl = sim.get("exclude", "no")
    out = [f'\t(symbol\n\t\t(lib_id {q(lib_id)})\n\t\t(at {x:g} {y:g} {a:g})\n\t\t(unit {unit})\n'
           f'\t\t(exclude_from_sim {excl})\n\t\t(in_bom yes)\n\t\t(on_board yes)\n\t\t(dnp no)\n'
           f'\t\t(uuid {q(uid("sym", ref))})\n']
    for i, (k, v, dx, dy) in enumerate(props):
        hide = "\n\t\t\t(hide yes)" if i >= 2 else ""
        out.append(f'\t\t(property {q(k)} {q(v)}\n\t\t\t(at {x + dx:g} {y + dy:g} 0){hide}\n'
                   f'\t\t\t(effects (font (size 1.27 1.27)))\n\t\t)\n')
    for p in pins:
        out.append(f'\t\t(pin {q(p)} (uuid {q(uid("pin", ref, p))}))\n')
    out.append(f'\t\t(instances\n\t\t\t(project {q(NAME)}\n\t\t\t\t(path {q("/" + uid("root"))}\n'
               f'\t\t\t\t\t(reference {q(ref)})\n\t\t\t\t\t(unit {unit})\n\t\t\t\t)\n\t\t\t)\n\t\t)\n\t)\n')
    return "".join(out)


def stub_end(pin: dict, at: tuple[float, float, float], length: float = 2.54
             ) -> tuple[tuple[float, float], tuple[float, float], float]:
    """Pin point, the stub's far end, and the outward direction (sheet degrees, Y down)."""
    px, py = pin["xy"]
    bx, by = pin["base"]          # base is toward the body (library frame)
    ox, oy = px - (bx - px), py - (by - py)
    p = place((px, py), at, None)
    o = place((ox, oy), at, None)
    d = math.hypot(o[0] - p[0], o[1] - p[1]) or 1
    end = (round(p[0] + (o[0] - p[0]) / d * length, 2), round(p[1] + (o[1] - p[1]) / d * length, 2))
    ang = math.degrees(math.atan2(-(end[1] - p[1]), end[0] - p[0])) % 360
    return (round(p[0], 2), round(p[1], 2)), end, ang


def main() -> None:
    libs_text: dict[str, str] = {}
    body: list[str] = []
    no_connects: list[tuple[float, float]] = []
    pwr_n = 0

    def power_symbol(net: str, xy: tuple[float, float], key: str) -> str:
        nonlocal pwr_n
        pwr_n += 1
        lib_id = f"power:{net}" if net != "PWR_FLAG" else "power:PWR_FLAG"
        libs_text.setdefault(lib_id, symbol_text(lib_id))
        ref = f"#PWR{pwr_n:02d}" if net != "PWR_FLAG" else f"#FLG{pwr_n:02d}"
        ang = 0
        return symbol_instance(ref, lib_id, net, "", (xy[0], xy[1], ang), ["1"])

    for ref, lib_id, value, fp, at, nets in PARTS:
        text = libs_text.setdefault(lib_id, symbol_text(lib_id))
        lib = _read_lib(sexpr.parse(text))
        pins = [p for p in lib.pins if p["unit"] in (0, 1) and p["style"] in (0, 1)]
        if nets is None:  # the Nano: by pin name, the rest get no-connect flags
            nets = {}
            for p in pins:
                n = NANO.get(p["name"])
                if n:
                    nets[p["num"]] = n
        body.append(symbol_instance(ref, lib_id, value, fp, at, sorted({p["num"] for p in pins})))
        for p in pins:
            pt, end, ang = stub_end(p, at)
            net = nets.get(p["num"])
            if net is None:
                no_connects.append(pt)
                continue
            body.append(wire(pt, end, f"{ref}.{p['num']}"))
            if net in POWER:
                body.append(power_symbol(net, end, f"{ref}.{p['num']}"))
            else:
                body.append(label(net, end, 180 if 90 < ang < 270 else 0, f"{ref}.{p['num']}"))
    for net, xy in FLAGS:
        body.append(power_symbol("PWR_FLAG", xy, f"flag.{net}"))
        body.append(wire(xy, (xy[0], xy[1] + 2.54), f"flag.{net}"))
        body.append(power_symbol(net, (xy[0], xy[1] + 2.54), f"flagnet.{net}"))
    for i, (x, y) in enumerate(no_connects):
        body.append(f'\t(no_connect (at {x:g} {y:g}) (uuid {q(uid("nc", i))}))\n')

    head = (f'(kicad_sch\n\t(version 20250114)\n\t(generator "anvil-circuits-gen")\n'
            f'\t(generator_version "10.0")\n\t(uuid {q(uid("root"))})\n\t(paper "A4")\n'
            f'\t(title_block (title "Heater controller showcase") (comment 1 "generated by '
            f'examples/heater/gen_kicad.py"))\n\t(lib_symbols\n')
    libs = "".join("\t\t" + t.replace("\n", "\n\t\t") + "\n" for t in libs_text.values())
    out = head + libs + "\t)\n" + "".join(body) + \
        f'\t(sheet_instances (path "/" (page "1")))\n\t(embedded_fonts no)\n)\n'
    (HERE / f"{NAME}.kicad_sch").write_text(out)
    pro = HERE / f"{NAME}.kicad_pro"
    if not pro.exists():
        pro.write_text('{"meta": {"filename": "heater.kicad_pro", "version": 3}}\n')
    print(f"wrote {NAME}.kicad_sch: {len(PARTS)} parts, {len(no_connects)} no-connects")


if __name__ == "__main__":
    main()
