"""Power per component: what anvil's heat studies need.

Three bases, always reported with the number:

- ``spice``: ngspice on the KiCad schematic alone (spice.run).
- ``estimate``: the board itself (MCU, USB bridge, LEDs, regulator) from
  datasheet supply currents in data/board_power.json. No emulator models
  power, so this is the only source for the chips.
- ``run``: the circuit around the MCU, driven by what the firmware did. The
  MCU symbol is excluded from simulation; its output pins become voltage
  sources, and each combination of high/low pins is solved as an operating
  point and weighted by the duties measured in the run (one-way co-simulation,
  plan section 6.5). For resistive loads the weighted average is exact;
  switching losses, capacitor ripple and thermal time constants are not
  modelled, and the result says so.
"""

from __future__ import annotations

import itertools
import json
import re
from pathlib import Path
from typing import Any

from . import spice
from .kicad_sch import read_sheet

DATA = json.loads((Path(__file__).parent / "data" / "board_power.json").read_text())

# KiCad MCU-module symbols -> runtime board type (their pins carry Arduino names)
MODULES = {"Arduino_Nano": "wokwi-arduino-nano", "Arduino_UNO": "wokwi-arduino-uno",
           "RaspberryPi_Pico": "wokwi-pi-pico"}
RAIL_PINS = {"+5V": 5.0, "5V": 5.0, "3V3": 3.3, "+3V3": 3.3}


class PowerError(ValueError):
    pass


def estimate(board: str, supply_V: float | None = None, load_5V_mA: float = 0.0,
             ) -> dict[str, dict[str, Any]]:
    """Board power with basis=estimate. supply_V: what feeds the regulator (VIN);
    None means the board is fed at its regulated voltage (USB), so no regulator loss.
    load_5V_mA: extra current the circuit draws from the board's regulated rail."""
    b = DATA["boards"].get(board)
    if b is None:
        raise PowerError(f"no power data for {board}; have {sorted(DATA['boards'])}")
    out: dict[str, dict[str, Any]] = {}
    v = b["logic_V"]
    mcu = b["mcu"]
    out[mcu["ref"]] = {"P_W": v * mcu["active_mA"] / 1000, "basis": "estimate",
                       "notes": mcu["basis"] + (f"; {mcu['note']}" if "note" in mcu else ""),
                       "source": DATA["sources"][mcu["source"]],
                       **({"lower_bound": True} if mcu.get("lower_bound") else {}),
                       **({"range_W": [v * r / 1000 for r in mcu["range_mA"]]}
                          if "range_mA" in mcu else {})}
    rail_mA = mcu["active_mA"] + load_5V_mA
    for p in b["parts"]:
        out[p["ref"]] = {"P_W": v * p["mA"] / 1000, "basis": "estimate", "notes": p["basis"],
                         "source": DATA["sources"][p["source"]]}
        rail_mA += p["mA"]
    reg = b.get("regulator")
    if reg and supply_V is not None:
        if supply_V < reg["out_V"] + reg["dropout_V"]:
            raise PowerError(f"{supply_V} V is below {reg['ref']} dropout "
                             f"({reg['out_V']} V + {reg['dropout_V']} V)")
        p_reg = (supply_V - reg["out_V"]) * rail_mA / 1000 + supply_V * reg["iq_mA"] / 1000
        out[reg["ref"]] = {"P_W": p_reg, "basis": "estimate",
                           "notes": f"linear regulator: ({supply_V} - {reg['out_V']}) V x "
                                    f"{rail_mA:.1f} mA load + {supply_V} V x {reg['iq_mA']} mA Iq",
                           "source": DATA["sources"][reg["source"]]}
    return out


def _mcu_symbol(sheets: list[Any]) -> tuple[dict[str, Any], str]:
    for sh in sheets:
        for s in sh.symbols:
            for key, board in MODULES.items():
                if key in s["lib_id"]:
                    return s, board
    raise PowerError("no MCU module symbol (Arduino Nano/Uno, Pico) in the schematic")


def _arduino_pin(name: str) -> str:
    """Schematic pin name -> runtime pin name: D9 -> 9, A0 -> A0."""
    m = re.fullmatch(r"D(\d+)", name)
    return m.group(1) if m else name


_NO_MODEL = re.compile(r"^(\S+)\s+__(\S+)\s*$")


def strip_unmodelled(netlist: str) -> tuple[str, list[str]]:
    """KiCad writes `U2 __U2` (no nodes) for a symbol with no SPICE model: no Sim.*
    fields and a reference that is not R/C/L/V/I. ngspice fails on such a line with
    only "fatal error". Drop them (the part is then an open circuit, exactly as if it
    were excluded from simulation) and return their references."""
    keep, refs = [], []
    for line in netlist.splitlines():
        m = _NO_MODEL.match(line.strip())
        if m and m.group(1).upper() == m.group(2).upper():
            refs.append(m.group(2))
            continue
        keep.append(line)
    return "\n".join(keep) + "\n", refs


BASIS_NOTES = {
    "run": "ngspice operating points weighted by pin duty from the firmware run; "
           "no switching losses or ripple",
    "worst": "ngspice operating point with every MCU output pin high (duty 1)",
    "spice": "ngspice operating point with every MCU pin low (no firmware run); "
             "loads switched by the MCU are off",
}


def run_power(netlist: str, sheets: list[Any], duty: dict[str, float],
              supplies: dict[str, float], cwd: Path | None = None,
              max_switching: int = 6, basis: str = "run") -> dict[str, Any]:
    """Average device power for the circuit around the MCU, given pin duties.

    netlist: KiCad's SPICE netlist with the MCU module excluded from simulation.
    sheets: read_sheet() results with nets (to find the MCU's pins and nets).
    duty: runtime pin name -> fraction of time high (sim.stats).
    supplies: net -> volts for external supplies (e.g. {"+12V": 12}).
    """
    mcu, board = _mcu_symbol(sheets)
    netlist, unmodelled = strip_unmodelled(netlist)
    vlogic = DATA["boards"][board]["logic_V"]
    fixed: dict[str, float] = dict(supplies)
    rails: dict[str, float] = {}  # nets the MCU board itself supplies (its regulator)
    switching: list[tuple[str, float]] = []  # (net, duty)
    pin_of_net: dict[str, str] = {}
    for p in mcu["pins"]:
        net = p["net"]
        if not net or net == "GND" or net.startswith("unconnected"):
            continue
        if p["name"] in RAIL_PINS:
            fixed.setdefault(net, RAIL_PINS[p["name"]])
            rails[net] = RAIL_PINS[p["name"]]
            continue
        if p["name"] in ("VIN",):
            continue  # fed by a supply given in `supplies`
        rp = _arduino_pin(p["name"])
        d = duty.get(rp, 0.0)
        pin_of_net[net] = rp
        if d >= 1 - 1e-6:
            fixed[net] = vlogic
        elif d > 1e-6:
            switching.append((net, d))
        else:
            fixed[net] = 0.0  # driven low (or input: the pin sinks nothing at 0 V either way)
    if len(switching) > max_switching:
        raise PowerError(f"{len(switching)} switching pins; the duty weighting enumerates "
                         f"2^n states and is capped at {max_switching}")
    totals: dict[str, float] = {}
    board_mA = 0.0  # current the board's rail delivers: its own rail pins plus MCU pin outputs
    states = []
    combos = list(itertools.product((0, 1), repeat=len(switching)))
    for combo in combos:
        w = 1.0
        volts = dict(fixed)
        for (net, d), bit in zip(switching, combo):
            w *= d if bit else 1 - d
            volts[net] = vlogic if bit else 0.0
        if w < 1e-9:
            continue
        lines = [netlist.rstrip().removesuffix(".end").rstrip()]
        for i, (net, v) in enumerate(sorted(volts.items())):
            lines.append(f"VSRC{i} {net} GND DC {v}")
        prep = spice.prepare("\n".join(lines) + "\n", [".op"])
        plots, _ = spice.run(prep, cwd=cwd)
        summ = spice.summarise(plots[-1], prep)
        if summ["balance"]["ok"] is False:
            raise PowerError(f"power balance failed in state {combo}: {summ['balance']}")
        order = sorted(volts)
        for net in list(rails) + list(pin_of_net):
            if net in volts:
                k = order.index(net)
                i = plots[-1].vectors.get(f"i(vsrc{k})") or plots[-1].vectors.get(f"vsrc{k}#branch")
                if i:
                    board_mA += w * max(0.0, -float(i[0])) * 1000  # type: ignore[arg-type]
        states.append({"pins_high": [pin_of_net[n] for (n, _), b in zip(switching, combo) if b],
                       "weight": w})
        for name, d in summ["devices"].items():
            totals[name] = totals.get(name, 0.0) + w * d["avg_W"]
    devices = {}
    for name, p in totals.items():
        if name.startswith("VSRC"):
            continue
        devices[name.removeprefix("X")] = {"P_W": p, "basis": basis, "notes": BASIS_NOTES[basis]}
    return {"devices": devices, "unmodelled": unmodelled, "states": states,
            "switching": dict(switching),
            "fixed_V": fixed, "rails": rails, "board": board, "mcu_ref": mcu["id"],
            "board_load_mA": board_mA}


def all_pins_high(project: Any) -> dict[str, float]:
    """Duty 1 on every MCU pin that has a net: the worst case for heat."""
    nl = project.netlist()
    sheets = [read_sheet(f, nl.pin_nets, project.name) for f in project.sheet_files()]
    mcu, _board = _mcu_symbol(sheets)
    return {_arduino_pin(p["name"]): 1.0 for p in mcu["pins"]
            if p["net"] and p["net"] != "GND" and not p["net"].startswith("unconnected")
            and p["name"] not in RAIL_PINS and p["name"] != "VIN"}


def table(project: Any, duty: dict[str, float] | None, supplies: dict[str, float],
          board_supply_net: str | None = None, basis: str = "run") -> dict[str, Any]:
    """Full power table for a project: the circuit (run basis if duties are given,
    else all pins low) plus the board (estimate basis)."""
    nl = project.netlist()
    sheets = [read_sheet(f, nl.pin_nets, project.name) for f in project.sheet_files()]
    res = run_power(project.spice_netlist(), sheets, duty or {}, supplies, cwd=project.root,
                    basis=basis)
    # current the circuit draws from the MCU board (its rail pins and its GPIOs) loads
    # its regulator
    load = res["board_load_mA"]
    vin = supplies.get(board_supply_net) if board_supply_net else None
    board = estimate(res["board"], vin, load_5V_mA=max(0.0, load))
    out = {f"{res['mcu_ref']}/{k}": v for k, v in board.items()}
    out.update(res["devices"])
    # Every part in the schematic gets a row: parts we could not estimate say why,
    # instead of silently missing from the table.
    no_model: list[str] = []
    excluded: list[str] = []
    for sh in sheets:
        for sym in sh.symbols:
            ref = sym["id"]
            if sym["kind"] != "part" or ref == res["mcu_ref"] or ref in out:
                continue
            if ref in res["unmodelled"]:
                why = ("no SPICE model (no Sim.* fields in KiCad); left open in the simulation, "
                       "so current through it is not counted anywhere")
                no_model.append(ref)
            elif sym["exclude_from_sim"]:
                why = "excluded from simulation in the schematic"
                excluded.append(ref)
            else:
                continue
            out[ref] = {"P_W": None, "basis": "not estimated", "value": sym["value"],
                        "lib_id": sym["lib_id"], "notes": why}
    skipped = sorted(no_model + excluded)
    warnings = []
    if no_model:
        warnings.append(f"no SPICE model, not estimated: {', '.join(sorted(no_model))}. The total "
                        "leaves them out. Give a part a model (KiCad Simulation Model dialog) to "
                        "include it.")
    if excluded:
        warnings.append(f"excluded from simulation, not estimated: {', '.join(sorted(excluded))}. "
                        "The total leaves them out.")
    return {"components": out, "duty": duty or {}, "states": res["states"],
            "not_estimated": sorted(skipped), "warnings": warnings,
            "supplies": supplies, "board": res["board"],
            "notes": "basis per component: 'run' = circuit weighted by the firmware run's pin "
                     "duties, 'spice' = circuit with MCU pins low, 'worst' = all MCU outputs "
                     "high, 'estimate' = board chips from datasheet currents, 'not estimated' "
                     "= no model or excluded (P_W null)"}
