"""Board reader: .kicad_pcb -> hit-map and board geometry.

Coordinates are KiCad's board frame: millimetres, Y pointing down, which is
also the frame of `kicad-cli pcb export svg` in page mode (no
--fit-page-to-board), so the app overlays the hit-map on that SVG with no
transform.

Rotation: KiCad stores angles in degrees, counter-clockwise as seen on
screen. With Y down that is a clockwise rotation in the maths sense, so a
footprint-local point (x, y) lands at fp + (x cos a + y sin a, -x sin a + y cos a).
Pad `at` positions are footprint-local and unrotated; the pad angle in the
file already includes the footprint's angle.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import sexpr
from .sexpr import Node

Point = tuple[float, float]


def rotate(p: Point, angle_deg: float) -> Point:
    if not angle_deg:
        return p
    a = math.radians(angle_deg)
    c, s = math.cos(a), math.sin(a)
    return (p[0] * c + p[1] * s, -p[0] * s + p[1] * c)


def _net_name(node: Node) -> str:
    """Net of an item: KiCad 10 writes (net "name"), older files (net 3 "name")."""
    n = sexpr.child(node, "net")
    if n is None or len(n) < 2:
        return ""
    return str(n[2]) if len(n) > 2 else str(n[1]) if isinstance(n[1], str) else ""


def _bbox(points: list[Point]) -> list[float] | None:
    if not points:
        return None
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return [min(xs), min(ys), max(xs), max(ys)]


def _shape_points(g: Node) -> list[Point]:
    """Sample points of a graphic item (fp_*/gr_*), in its own frame."""
    t = sexpr.tag(g) or ""
    kind = t.split("_", 1)[-1]
    if kind in ("line", "rect"):
        a, b = sexpr.xy(sexpr.child(g, "start")), sexpr.xy(sexpr.child(g, "end"))
        if kind == "rect":
            return [a, (b[0], a[1]), b, (a[0], b[1])]
        return [a, b]
    if kind == "arc":
        return [sexpr.xy(sexpr.child(g, k)) for k in ("start", "mid", "end")]
    if kind == "circle":
        c, e = sexpr.xy(sexpr.child(g, "center")), sexpr.xy(sexpr.child(g, "end"))
        r = math.dist(c, e)
        return [(c[0] + r * math.cos(k * math.pi / 8), c[1] + r * math.sin(k * math.pi / 8))
                for k in range(16)]
    if kind == "poly":
        pts = sexpr.child(g, "pts")
        return [sexpr.xy(p) for p in sexpr.children(pts, "xy")] if pts else []
    return []


@dataclass
class Board:
    path: Path
    thickness_mm: float
    copper_layers: list[str]
    nets: list[str]
    outline: list[list[Point]]          # closed loops, first is the largest
    footprints: list[dict[str, Any]] = field(default_factory=list)
    tracks: list[dict[str, Any]] = field(default_factory=list)
    vias: list[dict[str, Any]] = field(default_factory=list)
    zones: list[dict[str, Any]] = field(default_factory=list)

    def hitmap(self) -> dict[str, Any]:
        return {
            "frame": {"unit": "mm", "y": "down", "svg": "kicad-cli pcb export svg, page mode"},
            "outline": self.outline,
            "bbox": _bbox([p for loop in self.outline for p in loop]),
            "footprints": self.footprints,
            "tracks": self.tracks,
            "vias": self.vias,
            "zones": self.zones,
            "nets": self.nets,
        }


def _chain(segments: list[tuple[Point, Point]], tol: float = 1e-3) -> list[list[Point]]:
    """Join Edge.Cuts segments end to end into loops. Unclosed chains are kept as-is."""
    segs = list(segments)
    loops: list[list[Point]] = []
    close = lambda a, b: abs(a[0] - b[0]) < tol and abs(a[1] - b[1]) < tol  # noqa: E731
    while segs:
        a, b = segs.pop()
        loop = [a, b]
        grown = True
        while grown and not close(loop[0], loop[-1]):
            grown = False
            for i, (c, d) in enumerate(segs):
                if close(loop[-1], c):
                    loop.append(d)
                elif close(loop[-1], d):
                    loop.append(c)
                else:
                    continue
                segs.pop(i)
                grown = True
                break
        if close(loop[0], loop[-1]) and len(loop) > 2:
            loop.pop()
        loops.append(loop)

    def area(loop: list[Point]) -> float:
        return abs(sum(p[0] * q[1] - q[0] * p[1] for p, q in zip(loop, loop[1:] + loop[:1]))) / 2

    loops.sort(key=area, reverse=True)
    return loops


def _edge_segments(g: Node, place: Any = None) -> list[tuple[Point, Point]]:
    pts = _shape_points(g)
    if place is not None:
        pts = [place(p) for p in pts]
    kind = (sexpr.tag(g) or "").split("_", 1)[-1]
    if kind == "line" or kind == "arc":
        return list(zip(pts, pts[1:]))
    return list(zip(pts, pts[1:] + pts[:1]))


def read_board(path: str | Path) -> Board:
    path = Path(path)
    root = sexpr.parse(path.read_text(encoding="utf-8"))
    general = sexpr.child(root, "general")
    thickness = float(sexpr.value(general, "thickness", 1.6)) if general else 1.6
    layers = sexpr.child(root, "layers")
    copper = [str(l[1]) for l in (layers[1:] if layers else [])
              if isinstance(l, list) and len(l) > 1 and str(l[1]).endswith(".Cu")]

    nets: set[str] = set()
    edges: list[tuple[Point, Point]] = []
    for g in root[1:]:
        t = sexpr.tag(g) or ""
        if t.startswith("gr_") and sexpr.value(g, "layer") == "Edge.Cuts":
            edges += _edge_segments(g)

    board = Board(path, thickness, copper, [], [])

    for fp in sexpr.children(root, "footprint"):
        fx, fy, fa = sexpr.at(fp)
        side = "bottom" if str(sexpr.value(fp, "layer", "F.Cu")).startswith("B.") else "top"

        def place(p: Point, fx: float = fx, fy: float = fy, fa: float = fa) -> Point:
            q = rotate(p, fa)
            return (fx + q[0], fy + q[1])

        ref = sexpr.prop(fp, "Reference") or ""
        crt: list[Point] = []
        fab: list[Point] = []
        for g in fp[1:]:
            t = sexpr.tag(g) or ""
            if not t.startswith("fp_"):
                continue
            lay = str(sexpr.value(g, "layer", ""))
            pts = [place(p) for p in _shape_points(g)]
            if lay.endswith("CrtYd"):
                crt += pts
            elif lay.endswith("Fab"):
                fab += pts
            elif lay == "Edge.Cuts":
                edges += _edge_segments(g, place)
        pads = []
        for pad in sexpr.children(fp, "pad"):
            px, py, pa = sexpr.at(pad)
            size = sexpr.child(pad, "size")
            net = _net_name(pad)
            if net:
                nets.add(net)
            pads.append({
                "num": str(pad[1]),
                "kind": str(pad[2]),
                "shape": str(pad[3]) if len(pad) > 3 else "",
                "xy": list(place((px, py))),
                "angle": pa,
                "size": [float(size[1]), float(size[2])] if size else None,
                "net": net,
            })
        body = crt or fab or [tuple(p["xy"]) for p in pads]
        board.footprints.append({
            "id": ref,
            "value": sexpr.prop(fp, "Value") or "",
            "footprint": str(fp[1]),
            "xy": [fx, fy],
            "angle": fa,
            "side": side,
            "bbox": _bbox(body),
            "bbox_source": "courtyard" if crt else "fab" if fab else "pads",
            "pads": pads,
            "models": [str(m[1]) for m in sexpr.children(fp, "model")],
        })

    for i, seg in enumerate(sexpr.children(root, "segment")):
        net = _net_name(seg)
        nets.add(net)
        board.tracks.append({
            "id": f"t{i}", "net": net, "layer": sexpr.value(seg, "layer"),
            "width": sexpr.value(seg, "width"),
            "pts": [list(sexpr.xy(sexpr.child(seg, "start"))), list(sexpr.xy(sexpr.child(seg, "end")))],
        })
    for i, arc in enumerate(sexpr.children(root, "arc")):
        board.tracks.append({
            "id": f"a{i}", "net": _net_name(arc), "layer": sexpr.value(arc, "layer"),
            "width": sexpr.value(arc, "width"),
            "pts": [list(sexpr.xy(sexpr.child(arc, k))) for k in ("start", "mid", "end")],
        })
    for i, via in enumerate(sexpr.children(root, "via")):
        x, y, _ = sexpr.at(via)
        board.vias.append({"id": f"v{i}", "net": _net_name(via), "xy": [x, y],
                           "size": sexpr.value(via, "size")})
    for i, z in enumerate(sexpr.children(root, "zone")):
        poly = sexpr.child(z, "polygon")
        pts = sexpr.child(poly, "pts") if poly else None
        lay = sexpr.child(z, "layers") or sexpr.child(z, "layer")
        board.zones.append({
            "id": f"z{i}", "net": _net_name(z),
            "layers": [str(x) for x in lay[1:]] if lay else [],
            "pts": [list(sexpr.xy(p)) for p in sexpr.children(pts, "xy")] if pts else [],
        })

    board.outline = _chain(edges)
    nets.discard("")
    board.nets = sorted(nets)
    return board
