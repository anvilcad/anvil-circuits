"""Wiring documents as people write them (exo-trial F15/F16)."""
from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

import pytest
from websockets.asyncio.client import connect

from anvil_circuits import firmware
from anvil_circuits.server import run

from .conftest import my_port
from anvil_circuits.wiring import Wiring, WiringError, normalize

TRIAL = Path(__file__).parent / "data" / "trial_f15"


def test_board_given_as_type_resolves_with_warning() -> None:
    doc = normalize(json.loads((TRIAL / "wiring" / "mini3.wiring.json").read_text()), "mini3")
    assert doc["board"] == "nano"
    assert "not a part id" in doc["warnings"][0] and '"board": "nano"' in doc["warnings"][0]


def test_wokwi_diagram_and_bad_documents() -> None:
    wokwi = {"version": 1, "parts": [{"type": "wokwi-arduino-uno", "id": "uno", "top": 5, "left": 7},
                                     {"type": "wokwi-led", "id": "led1"}],
             "connections": [["led1:A", "uno:13", "green", []], ["led1:C", "uno:GND.1", "black", []]]}
    doc = normalize(wokwi, "d")
    assert doc["board"] == "uno" and (doc["parts"][0]["x"], doc["parts"][0]["y"]) == (7, 5)
    assert doc["wires"][0] == {"id": "w1", "from": "led1:A", "to": "uno:13", "color": "green"}
    with pytest.raises(WiringError, match="'ghost'"):
        normalize({**wokwi, "connections": [["ghost:1", "uno:13"]]}, "d")
    with pytest.raises(WiringError, match="unsupported part types"):
        normalize({"parts": [{"type": "wokwi-bogus", "id": "x"}]}, "d")
    two = {"board": "wokwi-arduino-uno", "parts": [{"type": "wokwi-arduino-uno", "id": "a"},
                                                    {"type": "wokwi-arduino-uno", "id": "b"}]}
    with pytest.raises(WiringError, match="board parts here"):
        normalize(two, "d")


def test_missing_wiring_says_what_to_create(tmp_path) -> None:
    with pytest.raises(WiringError) as e:
        Wiring.load(tmp_path, "mini", must_exist=True)
    assert str(tmp_path / "wiring" / "mini.wiring.json") in str(e.value)
    assert Wiring.load(tmp_path, "mini").doc["parts"] == []  # the editor's empty start


def test_trial_blink_runs(tmp_path) -> None:
    """The exact trial files that failed with 'coroutine raised StopIteration'."""
    try:
        firmware.arduino_cli()
    except firmware.FirmwareError:
        pytest.skip("arduino-cli not installed")
    proj = tmp_path / "p"
    shutil.copytree(TRIAL, proj)
    (proj / "p.kicad_pro").write_text("{}")

    async def scenario() -> None:
        srv = asyncio.create_task(run(port=(port := my_port())))
        await asyncio.sleep(0.3)
        try:
            async with connect(f"ws://127.0.0.1:{port}", max_size=2**26) as ws:
                n = 0

                async def call(m: str, **p: object) -> dict:
                    nonlocal n
                    n += 1
                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": n, "method": m, "params": p}))
                    while True:
                        r = json.loads(await asyncio.wait_for(ws.recv(), 120))
                        if r.get("id") == n:
                            return r

                await call("project.open", path=str(proj / "p.kicad_pro"))
                r = await call("wiring.get", name="nope")
                assert r["error"]["data"]["kind"] == "validation"
                assert "nope.wiring.json" in r["error"]["message"] and "mini" in r["error"]["message"]
                r = (await call("wiring.get"))["result"]
                assert r["exists"] is False and r["path"].endswith("wiring/main.wiring.json")
                r = await call("sim.script", firmware="blink", wiring="nope", seconds=0.1)
                assert r["error"]["data"]["kind"] == "validation"
                r = (await call("sim.script", firmware="blink", wiring="mini", seconds=1.0,
                                expect=[{"serial": "hello"},
                                        {"led": {"id": "ain1", "min": 0.4, "max": 0.6}}]))["result"]
                assert r["passed"], r["expect"]
                assert any("not a part id" in w for w in r.get("warnings", []))
                assert json.loads((proj / "wiring" / "mini.wiring.json").read_text())["board"] \
                    == "wokwi-arduino-nano"  # the user's file is not rewritten
        finally:
            srv.cancel()

    asyncio.run(scenario())


def test_four_wire_shapes_the_trial_tried() -> None:
    """F19: all of these crashed the JS runtime with 'reading indexOf'."""
    parts = [{"type": "wokwi-arduino-nano", "id": "nano"}, {"type": "wokwi-led", "id": "ain1"}]
    for wire in (["ain1:A", "nano:4"],
                 ["ain1:A", "nano:4", "green", ["v10", "h5"]],
                 {"a": "ain1:A", "b": "nano:4"},
                 {"from": {"part": "ain1", "pin": "A"}, "to": {"part": "nano", "pin": "4"}},
                 {"from": "ain1:A", "to": "nano:4"}):
        doc = normalize({"board": "nano", "parts": parts, "wires": [wire]}, "s")
        assert (doc["wires"][0]["from"], doc["wires"][0]["to"]) == ("ain1:A", "nano:4"), wire
    with pytest.raises(WiringError, match="unknown shape"):
        normalize({"parts": parts, "wires": [{"src": "ain1:A"}]}, "s")


def test_pin_must_exist_on_part() -> None:
    parts = [{"type": "wokwi-arduino-nano", "id": "nano"}, {"type": "wokwi-led", "id": "led"}]
    with pytest.raises(WiringError, match=r"no pin 'D4' \(Arduino digital pins are bare numbers: '4'\)"):
        normalize({"parts": parts, "wires": [["led:A", "nano:D4"]]}, "s")
    with pytest.raises(WiringError, match=r"no pin 'anode'.*valid pins: \['A', 'C'\]"):
        normalize({"parts": parts, "wires": [["led:anode", "nano:4"]]}, "s")
    w = Wiring(Path("x"), normalize({"parts": parts, "wires": []}, "s"))
    with pytest.raises(WiringError, match="no pin 'GND'"):
        w.apply("wire.add", **{"from": "led:C", "to": "nano:GND"})
