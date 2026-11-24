"""Schematic reader: .kicad_sch -> hit-map.

Coordinates are KiCad's schematic frame: millimetres from the page's top-left
corner, Y pointing down. That is exactly the viewBox of `kicad-cli sch export
svg`, so the app overlays the hit-map on the plotted SVG with no transform.

Library symbols are drawn in a Y-up frame. A library point (x, y) lands at
sym + M(mirror) * R(angle) * (x, -y), where the rotation is counter-clockwise
on screen. The tests check this against connectivity: every connected pin
must sit on a wire end, another pin, a label or a sheet pin.

Net names come from KiCad itself (`kicad-cli sch export netlist`, see
`netlist.py`), not from our own connectivity. Our union-find over wires is
only used to give wires and labels a net, and as a self-check.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import sexpr
from .sexpr import Node

Point = tuple[float, float]
PinNets = dict[tuple[str, str], str]  # (refdes, pin number) -> net name

_KEY = 1e-4  # mm; KiCad snaps to a 0.0254-1.27 mm grid, so this is generous


def _k(p: Point) -> tuple[int, int]:
    return (round(p[0] / _KEY), round(p[1] / _KEY))


def place(lib: Point, at: tuple[float, float, float], mirror: str | None) -> Point:
    # Rotate first, then mirror in the sheet frame. Measured on the KiCad 10
    # demos: of 530 pins on symbols both rotated and mirrored, 505 land on a
    # wire end with this order and only 265 with mirror-then-rotate.
    x, y = lib[0], -lib[1]
    a = math.radians(at[2])
    c, s = round(math.cos(a), 12), round(math.sin(a), 12)
    x, y = x * c + y * s, -x * s + y * c
    if mirror == "x":      # mirror about the horizontal axis
        y = -y
    elif mirror == "y":    # mirror about the vertical axis
        x = -x
    return (at[0] + x, at[1] + y)


def _unit_style(name: str) -> tuple[int, int]:
    """Sub-symbol names end in _<unit>_<body style>; 0 means 'all'."""
    parts = name.rsplit("_", 2)
    try:
        return int(parts[-2]), int(parts[-1])
    except (ValueError, IndexError):
        return 0, 0


def _graphic_points(g: Node) -> list[Point]:
    t = sexpr.tag(g)
    if t == "rectangle":
        a, b = sexpr.xy(sexpr.child(g, "start")), sexpr.xy(sexpr.child(g, "end"))
        return [a, b, (a[0], b[1]), (b[0], a[1])]
    if t in ("polyline", "bezier"):
        pts = sexpr.child(g, "pts")
        return [sexpr.xy(p) for p in sexpr.children(pts, "xy")] if pts else []
    if t == "circle":
        c = sexpr.xy(sexpr.child(g, "center"))
        r = float(sexpr.value(g, "radius", 0.0))
        return [(c[0] - r, c[1] - r), (c[0] + r, c[1] + r)]
    if t == "arc":
        return [sexpr.xy(sexpr.child(g, k)) for k in ("start", "mid", "end")]
    return []


@dataclass
class LibSymbol:
    pins: list[dict[str, Any]]   # {num, name, type, xy (lib frame), base (lib frame), unit, style}
    outline: list[tuple[int, int, list[Point]]]  # (unit, style, points)
    power: bool


def _read_lib(sym: Node) -> LibSymbol:
    pins: list[dict[str, Any]] = []
    outline: list[tuple[int, int, list[Point]]] = []
    power = sexpr.child(sym, "power") is not None
    for sub in sexpr.children(sym, "symbol"):
        unit, style = _unit_style(str(sub[1]))
        pts: list[Point] = []
        for g in sub[2:]:
            if not isinstance(g, list):
                continue
            if sexpr.tag(g) == "pin":
                x, y, a = sexpr.at(g)
                length = float(sexpr.value(g, "length", 0.0))
                r = math.radians(a)
                base = (x + length * math.cos(r), y + length * math.sin(r))
                # "~" is KiCad's empty marker for a pin number or name; its netlist
                # reports such a pin as "" (KiCad 9 demo flat_hierarchy, CONN_1)
                num = str(sexpr.value(g, "number", ""))
                nm = str(sexpr.value(g, "name", ""))
                pins.append({
                    "num": "" if num == "~" else num,
                    "name": "" if nm == "~" else nm,
                    "type": str(g[1]),
                    "xy": (x, y), "base": base, "unit": unit, "style": style,
                })
                pts += [(x, y), base]
            else:
                pts += _graphic_points(g)
        outline.append((unit, style, pts))
    return LibSymbol(pins, outline, power)


@dataclass
class Sheet:
    path: Path
    paper: str
    symbols: list[dict[str, Any]] = field(default_factory=list)
    wires: list[dict[str, Any]] = field(default_factory=list)
    labels: list[dict[str, Any]] = field(default_factory=list)
    junctions: list[Point] = field(default_factory=list)
    no_connects: list[Point] = field(default_factory=list)
    sheets: list[dict[str, Any]] = field(default_factory=list)

    def hitmap(self) -> dict[str, Any]:
        return {
            "frame": {"unit": "mm", "y": "down", "svg": "kicad-cli sch export svg"},
            "paper": self.paper,
            "symbols": self.symbols,
            "wires": self.wires,
            "labels": self.labels,
            "junctions": [list(p) for p in self.junctions],
            "no_connects": [list(p) for p in self.no_connects],
            "sheets": self.sheets,
        }


def _reference(sym: Node, project: str | None = None) -> tuple[str, list[str]]:
    """Reference of a placed symbol, plus all its instance references in this project.

    Since KiCad 7 the per-instance reference lives in (instances (project "name"
    (path "/..." (reference "R5")))). A sheet reused twice gives two paths, and
    a sheet file shared between projects (KiCad's own demos do this) carries
    one (project ...) block per project with different references, so only
    the open project's block counts. The Reference property is the fallback.
    """
    per_project: dict[str, list[str]] = {}
    inst = sexpr.child(sym, "instances")
    if inst is not None:
        for proj in sexpr.children(inst, "project"):
            refs = [str(r) for p in sexpr.children(proj, "path")
                    if (r := sexpr.value(p, "reference"))]
            per_project.setdefault(str(proj[1]), []).extend(refs)
    prop_ref = sexpr.prop(sym, "Reference") or ""
    if project is not None and per_project.get(project):
        refs = per_project[project]
    elif len(per_project) == 1:
        refs = next(iter(per_project.values()))
    else:
        refs = []
    return (refs[0] if refs else prop_ref), refs or [prop_ref]


def read_sheet(path: str | Path, pin_nets: PinNets | None = None,
               project: str | None = None) -> Sheet:
    path = Path(path)
    root = sexpr.parse(path.read_text(encoding="utf-8"))
    pin_nets = pin_nets or {}
    libs = {str(s[1]): _read_lib(s) for s in sexpr.children(sexpr.child(root, "lib_symbols") or
                                                             ["lib_symbols"], "symbol")}
    sheet = Sheet(path, str(sexpr.value(root, "paper", "A4")))

    for sym in sexpr.children(root, "symbol"):
        lib_id = str(sexpr.value(sym, "lib_id", ""))
        # (lib_name ...) overrides lib_id for the embedded copy when the two differ
        lib = libs.get(str(sexpr.value(sym, "lib_name", lib_id)))
        at = sexpr.at(sym)
        mirror = sexpr.value(sym, "mirror")
        unit = int(sexpr.value(sym, "unit", 1))
        style = int(sexpr.value(sym, "body_style", sexpr.value(sym, "convert", 1)))
        ref, refs = _reference(sym, project)
        pins = []
        pts: list[Point] = []
        if lib is not None:
            for p in lib.pins:
                if p["unit"] not in (0, unit) or p["style"] not in (0, style):
                    continue
                xy = place(p["xy"], at, mirror)
                pins.append({"num": p["num"], "name": p["name"], "type": p["type"],
                             "xy": [round(xy[0], 4), round(xy[1], 4)],
                             "net": pin_nets.get((ref, p["num"]))})
            for u, s, opts in lib.outline:
                if u in (0, unit) and s in (0, style):
                    pts += [place(q, at, mirror) for q in opts]
        pts += [tuple(p["xy"]) for p in pins]  # type: ignore[misc]
        bbox = ([min(p[0] for p in pts), min(p[1] for p in pts),
                 max(p[0] for p in pts), max(p[1] for p in pts)] if pts else None)
        sheet.symbols.append({
            "id": ref,
            "instances": refs,
            "uuid": sexpr.value(sym, "uuid"),
            "lib_id": lib_id,
            "value": sexpr.prop(sym, "Value") or "",
            "footprint": sexpr.prop(sym, "Footprint") or "",
            "unit": unit,
            "kind": "power" if (lib and lib.power) or ref.startswith("#") else "part",
            "xy": [at[0], at[1]], "angle": at[2], "mirror": mirror,
            "bbox": bbox,
            "pins": pins,
            "sim": {k: v for k in ("Sim.Device", "Sim.Type", "Sim.Pins", "Sim.Params",
                                   "Sim.Library", "Sim.Name", "Sim.Enable")
                    if (v := sexpr.prop(sym, k)) is not None},
            "exclude_from_sim": sexpr.value(sym, "exclude_from_sim") == "yes",
        })

    for i, w in enumerate(sexpr.children(root, "wire")):
        pts_node = sexpr.child(w, "pts")
        pts = [sexpr.xy(p) for p in sexpr.children(pts_node, "xy")] if pts_node else []
        sheet.wires.append({"id": f"w{i}", "pts": [list(p) for p in pts], "net": None})
    for kind in ("label", "global_label", "hierarchical_label"):
        for lab in sexpr.children(root, kind):
            x, y, a = sexpr.at(lab)
            sheet.labels.append({"id": f"{kind}:{lab[1]}@{x},{y}", "kind": kind,
                                 "text": str(lab[1]), "xy": [x, y], "angle": a, "net": None})
    sheet.junctions = [sexpr.xy(sexpr.child(j, "at")) for j in sexpr.children(root, "junction")]
    sheet.no_connects = [sexpr.xy(sexpr.child(j, "at")) for j in sexpr.children(root, "no_connect")]
    for sh in sexpr.children(root, "sheet"):
        x, y, _ = sexpr.at(sh)
        size = sexpr.child(sh, "size")
        w, h = (float(size[1]), float(size[2])) if size else (0.0, 0.0)
        sheet.sheets.append({
            "id": sexpr.prop(sh, "Sheetname") or sexpr.prop(sh, "Sheet name") or "",
            "file": sexpr.prop(sh, "Sheetfile") or sexpr.prop(sh, "Sheet file") or "",
            "bbox": [x, y, x + w, y + h],
            "pins": [{"name": str(p[1]), "xy": list(sexpr.xy(sexpr.child(p, "at")))}
                     for p in sexpr.children(sh, "pin")],
        })

    _assign_wire_nets(sheet)
    return sheet


class _DSU:
    def __init__(self) -> None:
        self.p: dict[Any, Any] = {}

    def find(self, a: Any) -> Any:
        self.p.setdefault(a, a)
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a: Any, b: Any) -> None:
        self.p[self.find(a)] = self.find(b)


def _on_segment(p: Point, a: Point, b: Point) -> bool:
    if min(a[0], b[0]) - _KEY <= p[0] <= max(a[0], b[0]) + _KEY and \
       min(a[1], b[1]) - _KEY <= p[1] <= max(a[1], b[1]) + _KEY:
        return abs((b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])) < 1e-6
    return False


def connectivity(sheet: Sheet) -> tuple[_DSU, list[Point]]:
    """Union-find over points joined by wires on one sheet.

    KiCad connects at wire ends, at junctions, and where a wire end, pin or
    label lands on another wire's span. Labels with the same text are joined
    by name, which this function does not do; it is per-geometry only.
    """
    dsu = _DSU()
    anchors: list[Point] = []
    for s in sheet.symbols:
        anchors += [tuple(p["xy"]) for p in s["pins"]]  # type: ignore[misc]
    anchors += [tuple(lab["xy"]) for lab in sheet.labels]  # type: ignore[misc]
    anchors += list(sheet.junctions)
    for sh in sheet.sheets:
        anchors += [tuple(p["xy"]) for p in sh["pins"]]  # type: ignore[misc]
    segs: list[tuple[Point, Point]] = []
    for w in sheet.wires:
        pts = [tuple(p) for p in w["pts"]]
        for a, b in zip(pts, pts[1:]):
            dsu.union(_k(a), _k(b))  # type: ignore[arg-type]
            segs.append((a, b))  # type: ignore[arg-type]
            anchors += [a, b]  # type: ignore[list-item]
    # Grid buckets so the point-on-segment test is not all-pairs (a 17-sheet
    # board took 8 s all-pairs). Cells are 5.08 mm, four default grid steps.
    cell = 5.08
    grid: dict[tuple[int, int], list[int]] = {}
    for i, (a, b) in enumerate(segs):
        x0, x1 = sorted((a[0], b[0]))
        y0, y1 = sorted((a[1], b[1]))
        for gx in range(int(x0 // cell), int(x1 // cell) + 1):
            for gy in range(int(y0 // cell), int(y1 // cell) + 1):
                grid.setdefault((gx, gy), []).append(i)
    for p in anchors:
        dsu.find(_k(p))
        for i in grid.get((int(p[0] // cell), int(p[1] // cell)), ()):
            a, b = segs[i]
            if _on_segment(p, a, b):
                dsu.union(_k(p), _k(a))
    return dsu, anchors


def _assign_wire_nets(sheet: Sheet) -> None:
    dsu, _ = connectivity(sheet)
    group_net: dict[Any, str] = {}
    for s in sheet.symbols:
        for p in s["pins"]:
            if p["net"]:
                group_net.setdefault(dsu.find(_k(tuple(p["xy"]))), p["net"])  # type: ignore[arg-type]
    for lab in sheet.labels:
        g = dsu.find(_k(tuple(lab["xy"])))  # type: ignore[arg-type]
        lab["net"] = group_net.get(g)
    for w in sheet.wires:
        w["net"] = group_net.get(dsu.find(_k(tuple(w["pts"][0]))))  # type: ignore[arg-type]
