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

BLINK = """void setup() { pinMode(13, OUTPUT); Serial.begin(115200); }
void loop() { digitalWrite(13, HIGH); Serial.println("on"); delay(500);
              digitalWrite(13, LOW); Serial.println("off"); delay(500); }
"""
BROKEN = "void setup() { pinMode(13, OUTPUT) }\nvoid loop() {}\n"


def test_wire_build_run_expect(fixture_project, tmp_path) -> None:
    """The whole Run stage over JSON-RPC: wire a board, write firmware, build, run, assert."""
    try:
        firmware.arduino_cli()
    except firmware.FirmwareError:
        pytest.skip("arduino-cli not installed")
    if not shutil.which("node"):
        pytest.skip("node not installed")
    proj = tmp_path / "p"
    shutil.copytree(fixture_project("pic_programmer"), proj)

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

                assert "result" in await call("project.open", path=str(proj))
                uno = (await call("wiring.op", op="part.add",
                                  part={"type": "wokwi-arduino-uno", "x": 0, "y": 0}))["result"]["id"]
                led = (await call("wiring.op", op="part.add",
                                  part={"type": "wokwi-led", "x": 100, "y": 0}))["result"]["id"]
                await call("wiring.op", op="wire.add", **{"from": f"{uno}:13", "to": f"{led}:A"})
                w2 = (await call("wiring.op", op="wire.add",
                                 **{"from": f"{led}:C", "to": f"{uno}:GND.1"}))["result"]["id"]
                # undo/redo round trip on the last wire
                await call("wiring.undo")
                doc = (await call("wiring.get"))["result"]
                assert [w["id"] for w in doc["wires"]] == ["w1"]
                await call("wiring.redo")
                doc = (await call("wiring.get"))["result"]
                assert [w["id"] for w in doc["wires"]] == ["w1", w2] and doc["board"] == uno
                assert (proj / "wiring" / "main.wiring.json").exists()

                await call("fw.write", name="broken", file="broken.ino", text=BROKEN)
                r = await call("fw.build", name="broken")
                assert r["result"]["ok"] is False
                d = r["result"]["diagnostics"]
                assert d and d[0]["line"] == 1 and d[0]["file"] == "broken.ino", d

                await call("fw.write", name="blink", file="blink.ino", text=BLINK)
                r = await call("sim.start", firmware="blink")
                assert r["result"]["board"] == uno, r
                r = await call("sim.expect", serial="on\\r\\noff", timeout_s=2)
                assert r["result"]["passed"], r
                r = await call("sim.expect", led={"id": led, "min": 0.4, "max": 0.6, "window_s": 2.0},
                               timeout_s=4)
                assert r["result"]["passed"], r
                r = await call("sim.expect", serial="never printed", timeout_s=0.3)
                assert r["result"]["passed"] is False
                await call("sim.stop")
        finally:
            srv.cancel()

    asyncio.run(scenario())


PICO_BLINK = """from machine import Pin
import time
led = Pin(15, Pin.OUT)
while True:
    led.toggle()
    print("t")
    time.sleep_ms(100)
"""


def test_pico_micropython_run(fixture_project, tmp_path) -> None:
    from anvil_circuits.paths import home
    if not (home() / "firmware" / firmware.MICROPYTHON["wokwi-pi-pico"]).exists():
        pytest.skip("MicroPython UF2 not installed")
    if not shutil.which("node"):
        pytest.skip("node not installed")
    proj = tmp_path / "p"
    shutil.copytree(fixture_project("pic_programmer"), proj)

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

                await call("project.open", path=str(proj))
                await call("wiring.op", name="pico", op="part.add",
                           part={"id": "pico", "type": "wokwi-pi-pico"})
                await call("wiring.op", name="pico", op="part.add",
                           part={"id": "led", "type": "wokwi-led"})
                await call("wiring.op", name="pico", op="wire.add",
                           **{"from": "pico:GP15", "to": "led:A"})
                await call("wiring.op", name="pico", op="wire.add",
                           **{"from": "led:C", "to": "pico:GND.1"})
                await call("fw.write", name="bad", file="main.py", text="while True\n  pass\n")
                r = (await call("fw.build", name="bad", board="wokwi-pi-pico"))["result"]
                assert not r["ok"] and r["diagnostics"][0]["line"] == 1
                await call("fw.write", name="pblink", file="main.py", text=PICO_BLINK)
                r = await call("sim.start", firmware="pblink", wiring="pico")
                assert r["result"]["board"] == "pico", r
                r = await call("sim.expect", serial="t\\r\\nt\\r\\nt", timeout_s=3)
                assert r["result"]["passed"], r
                r = await call("sim.expect", led={"id": "led", "min": 0.3, "max": 0.7, "window_s": 1.0},
                               timeout_s=4)
                assert r["result"]["passed"], r
                await call("sim.stop")
        finally:
            srv.cancel()

    asyncio.run(scenario())


def test_esp32_micropython_run(fixture_project, tmp_path) -> None:
    from anvil_circuits.paths import home
    if not (home() / "esp32" / "esp32-host").exists() or not (
            home() / "firmware" / firmware.MICROPYTHON["wokwi-esp32-devkit"]).exists():
        pytest.skip("ESP32 emulator not installed")
    proj = tmp_path / "p"
    shutil.copytree(fixture_project("pic_programmer"), proj)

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

                await call("project.open", path=str(proj))
                for part in ({"id": "esp", "type": "wokwi-esp32-devkit"}, {"id": "led", "type": "wokwi-led"}):
                    await call("wiring.op", name="esp", op="part.add", part=part)
                await call("wiring.op", name="esp", op="wire.add", **{"from": "esp:GPIO2", "to": "led:A"})
                await call("wiring.op", name="esp", op="wire.add", **{"from": "led:C", "to": "esp:GND.1"})
                await call("fw.write", name="eblink", file="main.py",
                           text=PICO_BLINK.replace("Pin(15", "Pin(2"))
                r = await call("sim.start", firmware="eblink", wiring="esp")
                assert r["result"]["board"] == "esp", r
                r = await call("sim.expect", serial="t\\r\\nt\\r\\nt", timeout_s=20)
                assert r["result"]["passed"], r
                r = await call("sim.expect", led={"id": "led", "min": 0.3, "max": 0.7, "window_s": 1.0},
                               timeout_s=6)
                assert r["result"]["passed"], r
                await call("sim.stop")
        finally:
            srv.cancel()

    asyncio.run(scenario())


def test_sim_script_timed_inputs(fixture_project, tmp_path) -> None:
    """sim.script: button pressed from 0.3 to 0.5 s of SIMULATED time, LED follows."""
    try:
        firmware.arduino_cli()
    except firmware.FirmwareError:
        pytest.skip("arduino-cli not installed")
    proj = tmp_path / "p"
    shutil.copytree(fixture_project("pic_programmer"), proj)
    btn = """void setup() { pinMode(2, INPUT_PULLUP); pinMode(13, OUTPUT); Serial.begin(115200); }
int last = -1;
void loop() { int p = digitalRead(2) == LOW; digitalWrite(13, p);
  if (p != last) { Serial.println(p ? "down" : "up"); last = p; } }
"""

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

                await call("project.open", path=str(proj))
                for part in ({"id": "uno", "type": "wokwi-arduino-uno"},
                             {"id": "btn", "type": "wokwi-pushbutton"}, {"id": "led", "type": "wokwi-led"}):
                    await call("wiring.op", op="part.add", part=part)
                for a, b in (("uno:2", "btn:1.l"), ("btn:2.r", "uno:GND.2"), ("uno:13", "led:A"),
                             ("led:C", "uno:GND.1")):
                    await call("wiring.op", op="wire.add", **{"from": a, "to": b})
                await call("fw.write", name="btn", file="btn.ino", text=btn)
                r = (await call("sim.script", firmware="btn", seconds=1.0,
                                inputs=[{"at_s": 0.3, "part": "btn", "control": "pressed", "value": True},
                                        {"at_s": 0.5, "part": "btn", "control": "pressed", "value": False}],
                                expect=[{"serial": "up\\r\\ndown\\r\\nup"},
                                        {"led": {"id": "led", "min": 0.15, "max": 0.25}},
                                        {"led": {"id": "led", "min": 0.9}, "from_s": 0.32, "to_s": 0.48},
                                        {"led": {"id": "led", "max": 0.05}, "from_s": 0.55}]))["result"]
                assert r["passed"], r["expect"]
                assert r["t_sim"] >= 1.0
        finally:
            srv.cancel()

    asyncio.run(scenario())


def test_heater_showcase_run_to_power(tmp_path) -> None:
    """The showcase end to end: run the firmware, then power from the measured duty.
    The run can stop mid-line on a loaded box, so a trailing partial line is allowed."""
    from pathlib import Path
    src = Path(__file__).resolve().parents[2] / "examples" / "heater"
    try:
        firmware.arduino_cli()
    except firmware.FirmwareError:
        pytest.skip("arduino-cli not installed")
    proj = tmp_path / "heater"
    shutil.copytree(src, proj, ignore=shutil.ignore_patterns(".anvil-circuits"))
    w = json.loads((proj / "wiring" / "main.wiring.json").read_text())
    w["parts"][1]["attrs"]["tau_s"] = 5  # fast plant for the test
    (proj / "wiring" / "main.wiring.json").write_text(json.dumps(w))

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
                        r = json.loads(await asyncio.wait_for(ws.recv(), 300))
                        if r.get("id") == n:
                            return r

                await call("project.open", path=str(proj / "heater.kicad_pro"))
                r = (await call("sim.script", firmware="heater", seconds=30,
                                # the last report within 3 K of the setpoint (approach is slow at the
                                # end: 59.1 C at 30 s in a trace, and slower under load)
                                expect=[{"serial": "T=(5[7-9]|60|61)\\.\\d duty=\\d+\\r\\n[^\\n]*$"}]))["result"]
                assert r["passed"], r["serial"][-300:]
                t = (await call("power.table", source="run", supplies={"+12V": 12},
                                board_supply_net="+12V"))["result"]
                c = t["components"]
                d9 = t["duty"]["9"]
                assert 0.3 < d9 < 0.7, d9
                assert abs(c["R5"]["P_W"] - d9 * 3.06) < 0.05, (c["R5"], d9)
                assert c["Q1"]["P_W"] < 0.005 and c["R5"]["basis"] == "run"
                assert 0.28 < c["A1/LM1117IMPX-5.0"]["P_W"] < 0.33
                assert c["A1/ATmega328P"]["basis"] == "estimate"
        finally:
            srv.cancel()

    asyncio.run(scenario())


def test_lockstep_step_over_rpc(fixture_project, tmp_path) -> None:
    """anvil-motion's coupling: start paused, then sim.step {pins, inputs} once per ms."""
    try:
        firmware.arduino_cli()
    except firmware.FirmwareError:
        pytest.skip("arduino-cli not installed")
    import time as _t
    proj = tmp_path / "p"
    shutil.copytree(fixture_project("pic_programmer"), proj)
    servo = (Path(__file__).resolve().parents[2] / "runtime" / "test" / "sketches" / "servo" /
             "servo.ino").read_text()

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

                await call("project.open", path=str(proj))
                for part in ({"id": "uno", "type": "wokwi-arduino-uno"}, {"id": "sv", "type": "wokwi-servo"}):
                    await call("wiring.op", op="part.add", part=part)
                await call("wiring.op", op="wire.add", **{"from": "uno:9", "to": "sv:PWM"})
                await call("fw.write", name="servo", file="servo.ino", text=servo)
                assert "result" in await call("sim.start", firmware="servo", paused=True)
                # held still while paused: no frames, no time passing
                await asyncio.sleep(0.3)
                r = (await call("sim.step", seconds=0.001, pins=["9"]))["result"]
                assert r["t_sim"] < 0.0011, r
                t0 = _t.perf_counter()
                last = None
                for _ in range(299):
                    last = (await call("sim.step", seconds=0.001, pins=["9"]))["result"]
                per_step_ms = (_t.perf_counter() - t0) / 299 * 1000
                assert abs(last["t_sim"] - 0.3) < 1e-6
                assert abs(last["pins"]["9"]["last_pulse_us"] - 544) < 5
                print(f"\nlockstep round trip: {per_step_ms:.2f} ms per 1 ms step")
                # sub-steps: 20 x 1 ms summaries in one reply
                t0 = _t.perf_counter()
                for _ in range(15):
                    r = (await call("sim.step", seconds=0.02, sub=0.001, pins=["9"]))["result"]
                per_ms = (_t.perf_counter() - t0) / 300 * 1000
                assert len(r["steps"]) == 20 and abs(r["t_sim"] - 0.6) < 1e-6
                assert r["steps"][-1]["pins"]["9"]["last_pulse_us"] is not None
                print(f"with sub=1 ms in 20 ms calls: {per_ms:.2f} ms of wall per 1 ms simulated")
                assert "display" in r and "serial" in r["display"]
                await call("wiring.op", op="part.add", part={"id": "b1", "type": "wokwi-pushbutton"})
                ins = (await call("sim.inputs"))["result"]
                assert ins == [{"part": "b1", "type": "wokwi-pushbutton",
                                "label": "Button (not wired to the board)", "board_pins": [],
                                "controls": [{"control": "pressed", "kind": "bool"}]}], ins
                bad = await call("sim.step", seconds=0.0215, sub=0.001, pins=["9"])
                assert "whole multiple" in bad["error"]["message"]
                r = await call("sim.step", seconds=0.001, pins=["99"])
                assert r["error"]["data"]["kind"] == "runtime" and "no pin 99" in r["error"]["message"]
        finally:
            srv.cancel()

    asyncio.run(scenario())


def test_trace_and_watch(fixture_project, tmp_path) -> None:
    """CR-motion-3 item 4: sketch lines with hit counts, and globals by name."""
    try:
        firmware.arduino_cli()
    except firmware.FirmwareError:
        pytest.skip("arduino-cli not installed")
    proj = tmp_path / "p"
    shutil.copytree(fixture_project("pic_programmer"), proj)
    stick = (Path(__file__).resolve().parents[2] / "runtime" / "test" / "sketches" / "stick" /
             "stick.ino").read_text()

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

                await call("project.open", path=str(proj))
                for part in ({"id": "uno", "type": "wokwi-arduino-uno"},
                             {"id": "js", "type": "wokwi-analog-joystick"}):
                    await call("wiring.op", op="part.add", part=part)
                for a, b in (("js:VCC", "uno:5V"), ("js:GND", "uno:GND.1"), ("js:HORZ", "uno:A0")):
                    await call("wiring.op", op="wire.add", **{"from": a, "to": b})
                await call("fw.write", name="stick", file="stick.ino", text=stick)
                assert "result" in await call("sim.start", firmware="stick", paused=True)
                r = (await call("sim.step", seconds=0.1, sub=0.01, pins=["2"],
                                inputs=[{"part": "js", "control": "x", "value": 1}],
                                trace={"every": 64}, watch=["loops", "lastX"]))["result"]
                sketch = [x for x in r["lines"] if x["file"] == "stick.ino"]
                assert sketch and all(isinstance(x["line"], int) for x in sketch), r["lines"][:5]
                assert {x["line"] for x in sketch} & {8, 9, 10}, sketch  # the loop body
                assert r["vars"]["lastX"] == 1023 and r["vars"]["loops"] > 100, r["vars"]
                bad = await call("sim.step", seconds=0.01, pins=["2"], watch=["y"])
                assert "locals are not watchable" in bad["error"]["message"]
                ins = (await call("sim.inputs"))["result"]
                js = next(i for i in ins if i["type"] == "wokwi-analog-joystick")
                assert js["label"] == "Joystick on A0" and js["board_pins"] == ["A0"], js
        finally:
            srv.cancel()

    asyncio.run(scenario())


def test_pico_arduino_run(tmp_path) -> None:
    """F17: an Arduino sketch built with arduino-pico runs on the emulated Pico; Serial is
    USB CDC, and the first byte the sketch reads is what was sent (no REPL kick)."""
    from anvil_circuits.paths import home
    if not (home() / "arduino" / "rp2040.VERSION").exists():
        pytest.skip("arduino-pico core not installed (scripts/tools.sh install pico_arduino)")
    proj = tmp_path / "p"
    (proj / "wiring").mkdir(parents=True)
    (proj / "p.kicad_pro").write_text("{}")
    (proj / "wiring" / "pico.wiring.json").write_text(json.dumps({
        "parts": [{"type": "wokwi-pi-pico", "id": "pico"}, {"type": "wokwi-led", "id": "led"}],
        "wires": [["pico:GP15", "led:A"], ["led:C", "pico:GND.1"]]}))
    sketch = """void setup(){ Serial.begin(115200); pinMode(15, OUTPUT); delay(200); Serial.println("hello"); }
void loop(){ digitalWrite(15, HIGH); delay(100); digitalWrite(15, LOW); delay(100);
  while (Serial.available()) { int c = Serial.read(); Serial.print("got:"); Serial.println(c); } }
"""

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
                        r = json.loads(await asyncio.wait_for(ws.recv(), 300))
                        if r.get("id") == n:
                            return r

                await call("project.open", path=str(proj / "p.kicad_pro"))
                await call("fw.write", name="pab", file="pab.ino", text=sketch)
                r = (await call("fw.build", name="pab", board="wokwi-pi-pico"))["result"]
                assert r["ok"], r["log"]
                assert r["uf2"].endswith("pab.ino.uf2")
                r = (await call("sim.script", firmware="pab", wiring="pico", seconds=2.0, build=False,
                                expect=[{"serial": "hello"},
                                        {"led": {"id": "led", "min": 0.4, "max": 0.6},
                                         "from_s": 0.5}]))["result"]
                assert r["passed"], r["expect"]
                r = await call("sim.start", firmware="pab", wiring="pico", build=False, paused=True)
                assert "result" in r, r
                await call("sim.step", seconds=0.5, pins=["GP15"])
                r = (await call("sim.step", seconds=0.5, pins=["GP15"],
                                inputs=[{"serial": "A"}]))["result"]
                assert "got:65" in r["display"]["serial"] and "got:13" not in r["display"]["serial"], r
                await call("sim.stop")
        finally:
            srv.cancel()

    asyncio.run(scenario())
