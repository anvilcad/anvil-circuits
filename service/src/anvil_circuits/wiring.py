"""Run-stage wiring diagrams: `wiring/<name>.wiring.json` in the project.

The shape is Wokwi's diagram.json with ids on wires (agreed with the anvil
app builder, 2026-11-24):

    {"name", "revision", "board": "<mcu part id>",
     "parts": [{"id", "type", "x", "y", "rotate"?, "attrs"?}],
     "wires": [{"id", "from": "part:pin", "to": "part:pin", "color"?}]}

Undo is kept here, in the service, not in the app: an agent may edit the same
diagram between a user's edit and their undo, and client-side inverse ops
would then undo the wrong thing (anvil's contract section 15 made the same
call for the engine). Each op stores the whole document before and after;
diagrams are a few kB.
"""

from __future__ import annotations

import copy
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

PART_TYPES = {
    "wokwi-arduino-uno", "wokwi-arduino-nano", "wokwi-pi-pico", "wokwi-esp32-devkit", "wokwi-led", "wokwi-pushbutton", "wokwi-potentiometer",
    "wokwi-servo", "wokwi-ssd1306", "wokwi-ntc-temperature-sensor", "wokwi-analog-joystick",
    "wokwi-slide-switch",
    # ours, not a wokwi-element: MOSFET + heater element with a first-order thermal model
    "anvil-heater",
}
# Inputs each part type takes in a running simulation (sim.input {part, control, value}),
# so a client can draw controls generically. Only parts the runtime implements; an
# analog joystick or slide switch is not a part yet.
CONTROLS: dict[str, list[dict[str, object]]] = {
    "wokwi-pushbutton": [{"control": "pressed", "kind": "bool"}],
    "wokwi-potentiometer": [{"control": "value", "kind": "range", "range": [0.0, 1.0]}],
    "wokwi-analog-joystick": [
        {"control": "x", "kind": "range", "range": [-1.0, 1.0],
         "note": "HORZ wiper: -1 = 0 V, +1 = VCC, 0 = mid-supply"},
        {"control": "y", "kind": "range", "range": [-1.0, 1.0],
         "note": "VERT wiper: -1 = 0 V, +1 = VCC (up), 0 = mid-supply"},
        {"control": "pressed", "kind": "bool", "note": "joins SEL to GND (active low)"}],
    "wokwi-slide-switch": [{"control": "position", "kind": "range", "range": [0, 1],
                            "note": "0: pin 2 joined to pin 1; 1: pin 2 joined to pin 3"}],
    "wokwi-ntc-temperature-sensor": [{"control": "temperature", "kind": "range",
                                      "range": [-55.0, 125.0], "unit": "degC",
                                      "note": "ignored while the part is coupled to a heater (attrs.thermal)"}],
}

_NICE = {"wokwi-pushbutton": "Button", "wokwi-potentiometer": "Pot",
         "wokwi-analog-joystick": "Joystick", "wokwi-slide-switch": "Switch",
         "wokwi-ntc-temperature-sensor": "Temperature sensor"}
_RAILS = {"5V", "3.3V", "3V3", "VIN", "VBUS", "VSYS", "IOREF", "AREF", "RESET"}


def board_pin_label(board_type: str, pin: str) -> str:
    """How a person names a board pin: D2 / A0 on Arduino, GP15 on the Pico, GPIO2 on ESP32."""
    if board_type.startswith("wokwi-arduino") and pin.isdigit():
        return f"D{pin}"
    return pin


def part_board_pins(doc: dict[str, Any], part_id: str) -> list[str]:
    """Board signal pins a part's pins are wired to (power and ground left out)."""
    parent: dict[str, str] = {}

    def find(a: str) -> str:
        parent.setdefault(a, a)
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for w in doc.get("wires", []):
        parent[find(w["from"])] = find(w["to"])
    board = doc.get("board")
    btype = next((p["type"] for p in doc["parts"] if p["id"] == board), "")
    mine = {find(k) for k in parent if k.split(":", 1)[0] == part_id}
    pins = []
    for k in parent:
        b, _, pin = k.partition(":")
        if b == board and find(k) in mine and not pin.startswith("GND") and pin not in _RAILS:
            lbl = board_pin_label(btype, pin.split(".")[0])
            if lbl not in pins:
                pins.append(lbl)
    return sorted(pins, key=lambda x: (len(x), x))


BOARDS = {"wokwi-arduino-uno", "wokwi-arduino-nano", "wokwi-pi-pico", "wokwi-esp32-devkit"}
_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class WiringError(ValueError):
    """Invalid op or document."""

# Valid pin names per part type. AVR boards and passive parts: wokwi-elements 1.9.2
# pinInfo names (what the app draws and the runtime reads). Pico and ESP32: the names
# the runtime drives (runtime/src/boards/pico.ts, esp32.ts), not the wokwi drawing's
# D2-style labels. Only GND.1 is ground on those two boards in the runtime, so GND.2
# would silently float; it is refused here rather than accepted.
PINS: dict[str, list[str]] = {
    "wokwi-arduino-uno": ["0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12",
                          "13", "A0", "A1", "A2", "A3", "A4", "A5", "A4.2", "A5.2", "AREF",
                          "IOREF", "RESET", "3.3V", "5V", "VIN", "GND.1", "GND.2", "GND.3"],
    "wokwi-arduino-nano": ["0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12",
                           "13", "11.2", "12.2", "13.2", "A0", "A1", "A2", "A3", "A4", "A5",
                           "A6", "A7", "AREF", "RESET", "RESET.2", "RESET.3", "3.3V", "5V",
                           "5V.2", "VIN", "GND.1", "GND.2", "GND.3"],
    "wokwi-pi-pico": [f"GP{i}" for i in range(23)] + ["GP25", "GP26", "GP27", "GP28",
                                                     "3V3", "VBUS", "VSYS", "GND.1"],
    "wokwi-esp32-devkit": [f"GPIO{g}" for g in (0, 1, 2, 3, 4, 5, 12, 13, 14, 15, 16, 17, 18,
                                                19, 21, 22, 23, 25, 26, 27, 32, 33, 34, 35,
                                                36, 39)] + ["3V3", "5V", "VIN", "GND.1"],
    "wokwi-led": ["A", "C"],
    "wokwi-pushbutton": ["1.l", "1.r", "2.l", "2.r"],
    "wokwi-potentiometer": ["GND", "SIG", "VCC"],
    "wokwi-servo": ["GND", "V+", "PWM"],
    "wokwi-ssd1306": ["DATA", "CLK", "DC", "RST", "CS", "3V3", "VIN", "GND"],
    "wokwi-ntc-temperature-sensor": ["GND", "VCC", "OUT"],
    "wokwi-analog-joystick": ["VCC", "VERT", "HORZ", "SEL", "GND"],
    "wokwi-slide-switch": ["1", "2", "3"],
    "anvil-heater": ["IN", "VCC", "GND"],
}


def check_endpoint(end: Any, types: dict[str, str], where: str) -> None:
    """part:pin, the part exists, the pin exists on its type; the error lists valid pins."""
    if not isinstance(end, str) or ":" not in end:
        raise WiringError(f"{where}: endpoint {end!r} must be 'part:pin', e.g. 'nano:4'")
    pid, pin = end.split(":", 1)
    if pid not in types:
        raise WiringError(f"{where}: part {pid!r} is not in parts {sorted(types)}")
    valid = PINS.get(types[pid])
    if valid is not None and pin not in valid:
        hint = f" (Arduino digital pins are bare numbers: '{pin[1:]}')" \
            if pin[:1] == "D" and pin[1:] in valid else ""
        raise WiringError(f"{where}: {types[pid]} {pid!r} has no pin {pin!r}{hint}; "
                          f"valid pins: {valid}")


def _wire_ends(w: Any) -> tuple[Any, Any, Any] | None:
    """(from, to, color) from any shape people write, or None if unrecognisable.
    Wokwi's [from, to, color, route]; {from, to}; {a, b}; {from: {part, pin}, ...}."""
    if isinstance(w, (list, tuple)) and len(w) >= 2:
        return w[0], w[1], w[2] if len(w) > 2 else None
    if isinstance(w, dict):
        a = w.get("from", w.get("a"))
        b = w.get("to", w.get("b"))
        if a is None or b is None:
            return None
        flat = [f"{e.get('part')}:{e.get('pin')}" if isinstance(e, dict) and "part" in e
                and "pin" in e else e for e in (a, b)]
        return flat[0], flat[1], w.get("color")
    return None


def normalize(doc: dict[str, Any], name: str) -> dict[str, Any]:
    """Accept what people actually write, and fail with the reason when it is not usable.

    - wires as {id?, from, to, color?} objects, or as Wokwi's [from, to, color?, ...]
      arrays (also under Wokwi's key "connections");
    - "board" as a part id, or as a part TYPE when exactly one part has it (a trial user
      wrote "wokwi-arduino-nano" and got "coroutine raised StopIteration"), or left out
      when the diagram has exactly one board part;
    - Wokwi's "top"/"left" as y/x.
    Unknown part types and wire endpoints naming missing parts are errors, listed.
    """
    parts = []
    for i, p in enumerate(doc.get("parts") or []):
        if not isinstance(p, dict) or not p.get("type"):
            raise WiringError(f"wiring {name!r}: part #{i} needs a type")
        q = dict(p)
        q.setdefault("id", f"{q['type'].removeprefix('wokwi-').split('-')[0]}{i + 1}")
        if "x" not in q and "left" in q:
            q["x"] = q["left"]
        if "y" not in q and "top" in q:
            q["y"] = q["top"]
        parts.append(q)
    unknown = sorted({p["type"] for p in parts} - PART_TYPES)
    if unknown:
        raise WiringError(f"wiring {name!r}: unsupported part types {unknown}; supported: "
                          f"{sorted(PART_TYPES)}")
    ids = {p["id"] for p in parts}
    types = {p["id"]: p["type"] for p in parts}
    wires = []
    for i, w in enumerate(doc.get("wires") or doc.get("connections") or []):
        ends = _wire_ends(w)
        if ends is None:
            raise WiringError(
                f"wiring {name!r}: wire #{i} {json.dumps(w)[:80]} has an unknown shape; use "
                f'{{"from": "led1:A", "to": "nano:4"}} or Wokwi\'s ["led1:A", "nano:4", "green", []]')
        a, b, color = ends
        for end in (a, b):
            check_endpoint(end, types, f"wiring {name!r} wire #{i} ({a} - {b})")
        wires.append({"id": (w.get("id") if isinstance(w, dict) else None) or f"w{i + 1}",
                      "from": a, "to": b, **({"color": color} if color else {})})
    boards = [p for p in parts if p["type"] in BOARDS]
    board = doc.get("board")
    warnings: list[str] = []
    if board and board not in ids:
        same_type = [p for p in boards if p["type"] == board]
        if len(same_type) == 1:
            warnings.append(f"wiring {name!r}: board {board!r} is a part type, not a part id; "
                            f"using part {same_type[0]['id']!r}. Set \"board\": "
                            f"\"{same_type[0]['id']}\" to silence this.")
            board = same_type[0]["id"]
        else:
            raise WiringError(f"wiring {name!r}: board {board!r} is not a part id; "
                              f"board parts here: {[p['id'] for p in boards] or 'none'}")
    if not board and len(boards) == 1:
        board = boards[0]["id"]
    out: dict[str, Any] = {"name": doc.get("name", name), "revision": int(doc.get("revision", 0)),
                           "board": board, "parts": parts, "wires": wires}
    if warnings:
        out["warnings"] = warnings  # reported to the caller, never written back to the file
    return out


class Wiring:
    def __init__(self, path: Path, doc: dict[str, Any]) -> None:
        self.path = path
        self.doc = doc
        self.undo_stack: list[dict[str, Any]] = []
        self.redo_stack: list[dict[str, Any]] = []

    @classmethod
    def load(cls, root: Path, name: str, must_exist: bool = False) -> Wiring:
        """Load `<root>/wiring/<name>.wiring.json` (or `<name>.diagram.json`, a Wokwi
        diagram.json). A missing file is an empty diagram for the editor (wiring.op builds
        it), but an error where a diagram must exist (sim.start, wiring.get)."""
        if not _NAME.match(name):
            raise WiringError(f"bad wiring name {name!r}")
        path = root / "wiring" / f"{name}.wiring.json"
        alt = root / "wiring" / f"{name}.diagram.json"
        if path.exists():
            doc = normalize(json.loads(path.read_text()), name)
        elif alt.exists():
            doc = normalize(json.loads(alt.read_text()), name)
        elif must_exist:
            have = sorted(f.name.split(".")[0] for f in (root / "wiring").glob("*.json")) \
                if (root / "wiring").is_dir() else []
            raise WiringError(
                f"no wiring {name!r}: expected {path} (format: docs/WIRING.md in anvil-circuits; "
                f"a Wokwi diagram.json saved as {alt.name} also works), or build one with "
                f"wiring.op part.add / wire.add. Wirings in this project: {have or 'none'}")
        else:
            doc = {"name": name, "revision": 0, "board": None, "parts": [], "wires": []}
        return cls(path, doc)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent)
        with os.fdopen(fd, "w") as fh:
            json.dump({k: v for k, v in self.doc.items() if k != "warnings"}, fh, indent=1)
        os.replace(tmp, self.path)

    # -- ops -----------------------------------------------------------------
    def _new_id(self, prefix: str, taken: set[str]) -> str:
        i = 1
        while f"{prefix}{i}" in taken:
            i += 1
        return f"{prefix}{i}"

    def _part(self, pid: str) -> dict[str, Any]:
        for p in self.doc["parts"]:
            if p["id"] == pid:
                return p
        raise WiringError(f"no part {pid!r}")

    def _endpoint(self, e: str) -> None:
        check_endpoint(e, {p["id"]: p["type"] for p in self.doc["parts"]}, "wire.add")

    def apply(self, op: str, **a: Any) -> dict[str, Any]:
        before = copy.deepcopy(self.doc)
        out: dict[str, Any] = {}
        d = self.doc
        if op == "part.add":
            part = dict(a["part"])
            if part.get("type") not in PART_TYPES:
                raise WiringError(f"unknown part type {part.get('type')!r}; v1 has "
                                  f"{sorted(PART_TYPES)}")
            taken = {p["id"] for p in d["parts"]}
            if not part.get("id"):
                stem = part["type"].removeprefix("wokwi-").split("-")[0]
                part["id"] = self._new_id(stem, taken)
            elif part["id"] in taken:
                raise WiringError(f"part id {part['id']!r} exists")
            d["parts"].append(part)
            if part["type"] in BOARDS and not d.get("board"):
                d["board"] = part["id"]
            out["id"] = part["id"]
        elif op == "part.move":
            p = self._part(a["id"])
            p["x"], p["y"] = a["x"], a["y"]
            if "rotate" in a:
                p["rotate"] = a["rotate"]
        elif op == "part.delete":
            self._part(a["id"])
            d["parts"] = [p for p in d["parts"] if p["id"] != a["id"]]
            pre = a["id"] + ":"
            d["wires"] = [w for w in d["wires"]
                          if not (w["from"].startswith(pre) or w["to"].startswith(pre))]
            if d.get("board") == a["id"]:
                d["board"] = None
        elif op == "wire.add":
            self._endpoint(a["from"])
            self._endpoint(a["to"])
            wid = self._new_id("w", {w["id"] for w in d["wires"]})
            w = {"id": wid, "from": a["from"], "to": a["to"]}
            if a.get("color"):
                w["color"] = a["color"]
            d["wires"].append(w)
            out["id"] = wid
        elif op == "wire.delete":
            if not any(w["id"] == a["id"] for w in d["wires"]):
                raise WiringError(f"no wire {a['id']!r}")
            d["wires"] = [w for w in d["wires"] if w["id"] != a["id"]]
        elif op == "attr.set":
            self._part(a["id"]).setdefault("attrs", {})[a["key"]] = a["value"]
        elif op == "board.set":
            if self._part(a["id"])["type"] not in BOARDS:
                raise WiringError(f"v1 boards: {sorted(BOARDS)}")
            d["board"] = a["id"]
        else:
            raise WiringError(f"unknown op {op!r}")
        d["revision"] = before["revision"] + 1
        self.undo_stack.append(before)
        self.redo_stack.clear()
        self.save()
        return {"revision": d["revision"], **out}

    def undo(self) -> dict[str, Any]:
        if not self.undo_stack:
            raise WiringError("nothing to undo")
        self.redo_stack.append(self.doc)
        rev = self.doc["revision"] + 1
        self.doc = self.undo_stack.pop()
        self.doc = {**self.doc, "revision": rev}  # revisions only go up
        self.save()
        return {"revision": rev}

    def redo(self) -> dict[str, Any]:
        if not self.redo_stack:
            raise WiringError("nothing to redo")
        self.undo_stack.append(self.doc)
        rev = self.doc["revision"] + 1
        self.doc = {**self.redo_stack.pop(), "revision": rev}
        self.save()
        return {"revision": rev}
