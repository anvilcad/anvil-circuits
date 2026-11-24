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


class Wiring:
    def __init__(self, path: Path, doc: dict[str, Any]) -> None:
        self.path = path
        self.doc = doc
        self.undo_stack: list[dict[str, Any]] = []
        self.redo_stack: list[dict[str, Any]] = []

    @classmethod
    def load(cls, root: Path, name: str) -> Wiring:
        if not _NAME.match(name):
            raise WiringError(f"bad wiring name {name!r}")
        path = root / "wiring" / f"{name}.wiring.json"
        if path.exists():
            doc = json.loads(path.read_text())
        else:
            doc = {"name": name, "revision": 0, "board": None, "parts": [], "wires": []}
        return cls(path, doc)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent)
        with os.fdopen(fd, "w") as fh:
            json.dump(self.doc, fh, indent=1)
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
        if not isinstance(e, str) or ":" not in e:
            raise WiringError(f"endpoint {e!r} must be 'part:pin'")
        self._part(e.split(":", 1)[0])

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
