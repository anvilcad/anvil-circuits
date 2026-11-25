"""The bridge to anvil (anvil CONTRACT section 40): board -> parts, power -> heat, T back.

circuitsd is an ordinary client of anvil's engine (ws://127.0.0.1:7878 by
default). It never edits anvil's project except through `link.put` and
`link.update`, which the engine records as one history entry and which only
run when the user (or an agent, as a proposal the user accepts) asks.

What a link contains:
- `<link>_pcb`: the board outline extruded to its thickness, in FR-4.
- `<link>_<ref>`: one box per component that dissipates at least
  `min_power_W` (default 10 mW), sitting on the board's top face. Its
  footprint is the courtyard; its height and material come from PACKAGES
  below, keyed by footprint name, with the basis of each number stated.
  Parts of a module (an Arduino Nano's regulator, MCU, USB bridge) are summed
  into the module's one box: the board under it is not modelled.
- `P_<link>_<ref>`: the component's power, with the basis from power.table
  (run, estimate) and source `anvil-circuits:<link>#<ref>`.

Coordinates: KiCad is Y-down in mm from the page corner; anvil is SI and
right-handed. The board is moved so its outline's lower-left corner is at the
origin, with Y flipped and the board's bottom face at z = 0.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from websockets.asyncio.client import connect

from .kicad_pcb import read_board

ENGINE_URL = "ws://127.0.0.1:7878"

# Footprint name pattern -> body height (mm), material id, basis text.
# Heights are nominal body heights above the board; they set the box, not the
# electrical behaviour. Materials are anvil materials-DB ids (cited rows).
PACKAGES: list[tuple[str, float, str, str]] = [
    (r"^Arduino_Nano", 8.0, "fr4", "module on 2.54 mm headers: 1.6 mm board + parts, ~8 mm total (nominal)"),
    (r"^TO-220.*Vertical", 15.6, "epoxy-mould-compound",
     "TO-220 body ~10 x 4.5 x 15.6 mm standing (JEDEC TO-220AB outline, nominal)"),
    (r"^R_Axial_Power_L(\d+(?:\.\d+)?)mm_W(\d+(?:\.\d+)?)mm", -2, "alumina-96",
     "power resistor body: height = body width W from the footprint name"),
    (r"^R_Axial_DIN0207", 2.5, "epoxy-mould-compound", "DIN0207 body diameter 2.5 mm"),
    (r"^LED_D5\.0mm", 8.6, "epoxy-mould-compound", "5 mm LED, ~8.6 mm tall (nominal)"),
    (r"^CP_Radial_D(\d+(?:\.\d+)?)mm", 11.5, "epoxy-mould-compound", "radial electrolytic, ~11.5 mm (nominal)"),
]
DEFAULT_PACKAGE = (3.0, "epoxy-mould-compound", "unknown package: 3 mm box (nominal)")


class LinkError(RuntimeError):
    pass


def package_for(footprint: str) -> tuple[float, str, str]:
    name = footprint.split(":")[-1]
    for pat, h, mat, basis in PACKAGES:
        m = re.match(pat, name)
        if m:
            if h == -2:  # height from the footprint name's body width
                return float(m.group(2)), mat, basis
            return h, mat, basis
    return DEFAULT_PACKAGE


def pid_of(link_id: str, ref: str) -> str:
    """Part id: an identifier, because studies name parts in expressions (inside(),
    volume(), max()) where a dot would read as attribute access."""
    return re.sub(r"\W", "_", f"{link_id}_{ref}")


def board_hash(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass
class Plan:
    parts: list[dict[str, Any]]
    parameters: dict[str, dict[str, Any]]
    basis: dict[str, str]
    skipped: dict[str, str]           # ref -> why it is not a part
    frame: dict[str, Any]             # how KiCad mm map to anvil


def _mm(v: float) -> str:
    return f"{round(v, 4)} mm"


def plan(board_file: Path, link_id: str, power: dict[str, Any],
         min_power_W: float = 0.01, include: list[str] | None = None) -> Plan:
    """Turn a board and a power table into link.update parts and parameters."""
    b = read_board(board_file)
    if not b.outline:
        raise LinkError(f"{board_file.name} has no Edge.Cuts outline")
    loop = b.outline[0]
    x0 = min(p[0] for p in loop)
    y1 = max(p[1] for p in loop)
    to = lambda x, y: (x - x0, y1 - y)  # noqa: E731  KiCad (Y down) -> anvil (Y up), mm
    t = b.thickness_mm
    ring = [to(*p) for p in loop]
    # anvil's engine extrudes along the sketch face's normal, which follows the
    # winding: the Y flip turns KiCad's outline clockwise, and a clockwise
    # polygon extruded DOWN (z -t..0), leaving every component floating 1.6 mm
    # above the board with no contact (found 2026-11-24). Force counter-clockwise.
    area2 = sum(a[0] * b_[1] - b_[0] * a[1] for a, b_ in zip(ring, ring[1:] + ring[:1]))
    if area2 < 0:
        ring.reverse()
    pts = [[_mm(a), _mm(c)] for a, c in ring]
    parts: list[dict[str, Any]] = [{
        "id": pid_of(link_id, "pcb"), "material": "fr4", "origin": {"ref": "pcb"},
        "features": [
            {"op": "sketch", "id": "s1", "shapes": [{"type": "polygon", "points": pts}]},
            {"op": "extrude", "id": "e1", "sketch": "s1", "distance": _mm(t)},
        ]}]
    # power per footprint ref: module sub-parts ("A1/LM1117...") sum into "A1"
    per_ref: dict[str, dict[str, Any]] = {}
    fps = {f["id"]: f for f in b.footprints}
    unestimated: dict[str, str] = {}
    for key, comp in power.get("components", {}).items():
        ref = key.split("/")[0]
        if comp.get("P_W") is None:  # power.table's "not estimated" rows (no model / excluded)
            unestimated[ref] = f"not estimated: {comp.get('notes', '')}"
            continue
        # SPICE element names carry a type letter KiCad adds (TH1 -> RTH1, Q1 -> XQ1)
        if ref not in fps and ref[1:] in fps:
            ref = ref[1:]
        e = per_ref.setdefault(ref, {"P_W": 0.0, "bases": set(), "items": []})
        e["P_W"] += comp["P_W"]
        e["bases"].add(comp["basis"])
        e["items"].append(key)
    parameters: dict[str, dict[str, Any]] = {}
    basis: dict[str, str] = {}
    skipped: dict[str, str] = {r: why for r, why in unestimated.items() if r not in per_ref}
    for ref, e in sorted(per_ref.items()):
        fp = fps.get(ref)
        if fp is None:
            skipped[ref] = "in the schematic, not on the board"
            continue
        if fp["side"] != "top":
            skipped[ref] = "bottom-side parts are not modelled in v1"
            continue
        if e["P_W"] < min_power_W and not (include and ref in include):
            skipped[ref] = f"{e['P_W'] * 1000:.2f} mW < {min_power_W * 1000:g} mW threshold"
            continue
        h, mat, hbasis = package_for(fp["footprint"])
        bx0, by0, bx1, by1 = fp["bbox"]
        (ax0, ay0), (ax1, ay1) = to(bx0, by1), to(bx1, by0)
        pid = pid_of(link_id, ref)
        parts.append({
            "id": pid, "material": mat, "origin": {"ref": ref},
            "features": [
                {"op": "sketch", "id": "s1", "shapes": [{
                    "type": "rect", "c": [_mm((ax0 + ax1) / 2), _mm((ay0 + ay1) / 2)],
                    "w": _mm(ax1 - ax0), "h": _mm(ay1 - ay0)}]},
                {"op": "extrude", "id": "e1", "sketch": "s1", "distance": _mm(h)},
                {"op": "transform", "id": "t1", "translate": ["0 mm", "0 mm", _mm(t)]},
            ]})
        name = f"P_{link_id}_{ref}".replace(".", "_").replace("-", "_")
        b_ = "+".join(sorted(e["bases"]))
        parameters[name] = {"value": f"{e['P_W']:.6g} W",
                            "source": f"anvil-circuits:{link_id}#{ref}", "origin": {"ref": ref}}
        basis[name] = f"{b_} ({', '.join(e['items'])}); box {fp['bbox_source']} x {h} mm: {hbasis}"
    return Plan(parts, parameters, basis, skipped,
                {"unit": "mm", "origin_kicad": [x0, y1], "y": "flipped", "board_z": [0, t]})


def study_template(p: Plan, link_id: str, h_conv: str = "10 W/(m^2*K)",
                   ambient: str = "298.15 K") -> dict[str, Any]:
    """A steady heat study over the linked parts, for a user or agent to accept.

    Each powered part is a uniform volume source P/volume(part)*inside(part).
    Every outer face loses heat as h*(Ta - T); where parts touch, the engine's
    default is perfect contact. h is a labelled placeholder (still air,
    convection plus radiation) until a case model replaces it.
    """
    ids = [x["id"] for x in p.parts]
    part_of = {x["origin"]["ref"]: x["id"] for x in p.parts}
    terms = [f"{name}/volume({part_of[v['origin']['ref']]})*inside({part_of[v['origin']['ref']]})"
             for name, v in p.parameters.items()]
    src = " + ".join(terms) if terms else "0 W/m^3"
    q: list[dict[str, Any]] = [{"name": "T", "kind": "field", "unit": "K", "region": ids}]
    eqs: list[dict[str, Any]] = [{"id": "heat", "kind": "pde", "region": ids,
                                  "expr": f"0 = div(k*grad(T)) + {src}"}]
    outs: list[dict[str, Any]] = [{"quantity": "T", "viz": "heatmap", "display_unit": "degC"}]
    for x in p.parts[1:]:
        ref = x["origin"]["ref"]
        # max: what derating needs; in study equations since engine 520afaa (CR-32),
        # exact at the vertices for linear fields, 0.08 K low on a P2 board (measured
        # by the engine builder). mean: what the Run-stage coupling uses.
        for kind in ("max", "mean"):
            nm = f"T{kind}_{ref}"
            q.append({"name": nm, "kind": "scalar", "unit": "K"})
            eqs.append({"id": f"{kind}_{ref}", "kind": "algebraic",
                        "expr": f"{nm} = {kind}(T, {x['id']})"})
            outs.append({"quantity": nm, "viz": "value", "display_unit": "degC"})
    bcs = [{"equation": "heat", "on": r["name"], "type": "flux", "expr": "h*(Ta - T)"}
           for r in regions_for(p, link_id)]
    return {
        "id": f"{link_id}-heat",
        "question": f"Steady temperatures of board {link_id} from its component power",
        "quantities": q,
        "constants": [
            {"name": "h", "value": h_conv,
             "source": "placeholder for still air, convection plus radiation (radiation alone is "
                       "about 6 W/(m^2*K) near room temperature at emissivity 0.8: Guenin, "
                       "Electronics Cooling, 2001-02, https://www.electronics-cooling.com/2001/02/"
                       "dont-underestimate-radiation-in-electronic-cooling/); replace with the case model"},
            {"name": "Ta", "value": ambient, "source": "assumed ambient, 25 C"}],
        "equations": eqs,
        "boundary_conditions": bcs,
        "outputs": outs,
        "checks": ["units", "energy_balance"],
    }


def regions_for(p: Plan, link_id: str) -> list[dict[str, str]]:
    """Regions the study template uses (region.set calls)."""
    out = [{"name": f"{pid_of(link_id, 'pcb')}.all", "part": pid_of(link_id, "pcb"), "select": "all"}]
    for x in p.parts[1:]:
        out.append({"name": f"{x['id']}.top", "part": x["id"], "select": "faces_of:e1.top"})
        out.append({"name": f"{x['id']}.side", "part": x["id"], "select": "faces_of:e1.side"})
    return out


class Engine:
    """Minimal JSON-RPC client for anvil's engine."""

    def __init__(self, url: str = ENGINE_URL) -> None:
        self.url = url
        self.ws: Any = None
        self.n = 0
        self.notes: list[dict[str, Any]] = []

    async def __aenter__(self) -> Engine:
        try:
            self.ws = await connect(self.url, max_size=2**27, open_timeout=5)
        except OSError as e:
            raise LinkError(f"anvil engine not reachable at {self.url}: {e}") from None
        await self.call("engine.hello", client="anvil-circuits")
        return self

    async def __aexit__(self, *a: Any) -> None:
        await self.ws.close()

    async def call(self, method: str, **params: Any) -> Any:
        self.n += 1
        await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method,
                                       "params": params}))
        while True:
            m = json.loads(await asyncio.wait_for(self.ws.recv(), 900))
            if m.get("id") == self.n:
                if "error" in m:
                    raise LinkError(f"engine {method}: {m['error'].get('message')} "
                                    f"({m['error'].get('data', {}).get('kind')})")
                return m["result"]
            self.notes.append(m)

    async def wait_done(self, study: str, timeout: float = 900) -> str:
        for m in self.notes:
            if m.get("method") == "study.done" and m["params"].get("id") == study:
                return str(m["params"]["status"])
        while True:
            m = json.loads(await asyncio.wait_for(self.ws.recv(), timeout))
            if m.get("method") == "study.done" and m["params"].get("id") == study:
                return str(m["params"]["status"])


MATERIALS = json.loads((Path(__file__).parent / "data" / "materials.json").read_text())["rows"]


async def ensure_materials(e: Engine, ids: set[str]) -> list[str]:
    """Add our cited rows for any material the engine's DB lacks. Existing rows win:
    the user's DB (or its research agent) may know better."""
    added = []
    for mid in sorted(ids):
        try:
            await e.call("materials.get", id=mid)
            continue
        except LinkError:
            pass
        rows = [r for r in MATERIALS if r["material_id"] == mid]
        if not rows:
            raise LinkError(f"material {mid!r} is neither in anvil's DB nor in our cited rows")
        for r in rows:
            await e.call("materials.put", record={**r, "kind": "solid"})
        added.append(mid)
    return added


async def push(board_file: Path, link_id: str, power: dict[str, Any], engine_url: str,
               source_rel: str, label: str | None = None, min_power_W: float = 0.01,
               include: list[str] | None = None) -> dict[str, Any]:
    """link.put + link.update against the engine's open project. One history entry."""
    p = plan(board_file, link_id, power, min_power_W, include)
    async with Engine(engine_url) as e:
        proj = await e.call("project.get")
        added = await ensure_materials(e, {x["material"] for x in p.parts})
        try:
            await e.call("link.get", id=link_id)
        except LinkError:
            await e.call("link.put", link={
                "id": link_id, "service": "anvil-circuits", "kind": "pcb",
                "source": {"file": source_rel, "hash": board_hash(board_file),
                           **({"label": label} if label else {})},
                "parts": [], "parameters": [], "status": "fresh"})
        res = await e.call("link.update", id=link_id,
                           source={"hash": board_hash(board_file), **({"label": label} if label else {})},
                           parts=p.parts, parameters=p.parameters, basis=p.basis)
    return {"link": link_id, "engine_project": proj.get("name"), "update": res,
            "materials_added": added,
            "parts": [x["id"] for x in p.parts], "parameters": p.parameters,
            "basis": p.basis, "skipped": p.skipped, "frame": p.frame}


def run_stage_coupling(temps: dict[str, Any], power: dict[str, Any], sensor: str,
                       heater: str, ambient_C: float = 25.0) -> dict[str, Any] | None:
    """What the Run stage's heater module should use as R_th so its NTC reads what
    the real board would: (T_sensor - T_ambient) / P_heater from the steady solve.

    Approximate: every other powered part also warms the sensor, so this lumps
    their effect into the heater's coefficient at today's operating point.
    """
    t = temps.get("components", {}).get(sensor, {}).get("T_mean_C")
    ph = sum(c["P_W"] or 0.0 for k, c in power.get("components", {}).items()
             if k.split("/")[0] in (heater, "R" + heater, "X" + heater))
    if t is None or ph <= 0:
        return None
    return {"part_attr": "r_th_K_per_W", "value": round((t - ambient_C) / ph, 2),
            "basis": f"steady solve: ({t:.1f} - {ambient_C}) C / {ph:.3f} W at {sensor}; lumps "
                     f"the other parts' heat in, so it holds near this operating point only"}


async def temperatures(link_id: str, study: str, engine_url: str) -> dict[str, Any]:
    """Max and mean temperature per linked component from a solved study."""
    async with Engine(engine_url) as e:
        r = await e.call("study.result", id=study)
    sc = r.get("scalars", {})
    out: dict[str, dict[str, Any]] = {}
    for name, v in sc.items():
        m = re.fullmatch(r"T(max|mean)_(.+)", name)
        if m:
            unit = v.get("unit", "K")
            val = float(v["value"]) - (273.15 if unit == "K" else 0.0)
            out.setdefault(m.group(2), {})[f"T_{m.group(1)}_C"] = round(val, 2)
    rng = (r.get("fields", {}).get("T") or {}).get("range")
    return {"study": study, "status": r.get("status"), "stale_links": r.get("stale_links", []),
            "field_range_C": rng,
            "checks": [{k: c.get(k) for k in ("name", "status", "detail")} for c in r.get("checks", [])],
            "components": out}
