from __future__ import annotations

import asyncio
import json
import shutil

from websockets.asyncio.client import connect

from anvil_circuits.server import run

from .conftest import my_port


def test_open_views_and_watch(fixture_project, tmp_path) -> None:
    proj = tmp_path / "p"
    shutil.copytree(fixture_project("pic_programmer"), proj)

    async def scenario() -> None:
        srv = asyncio.create_task(run(port=(port := my_port())))
        await asyncio.sleep(0.3)
        try:
            async with connect(f"ws://127.0.0.1:{port}", max_size=2**26) as ws:
                async def call(i: int, m: str, **p: object) -> dict:
                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": i, "method": m, "params": p}))
                    while True:
                        r = json.loads(await ws.recv())
                        if r.get("id") == i:
                            return r
                r = await call(1, "view.board", svg=False)
                assert r["error"]["data"]["kind"] == "validation"
                r = await call(2, "project.open", path=str(proj))
                assert r["result"]["sheets"] == ["pic_programmer.kicad_sch", "pic_sockets.kicad_sch"]
                r = await call(3, "view.board", svg=False)
                assert len(r["result"]["hitmap"]["footprints"]) == 63
                r = await call(4, "nope")
                assert r["error"]["data"]["kind"] == "not_supported"
                b = proj / "pic_programmer.kicad_pcb"
                b.write_text(b.read_text().replace('(property "Reference" "R1"',
                                                   '(property "Reference" "R1000"', 1))
                msg = json.loads(await asyncio.wait_for(ws.recv(), 5))
                assert msg["method"] == "doc.changed"
                assert msg["params"]["added"] == ["R1000"] and msg["params"]["removed"] == ["R1"]
        finally:
            srv.cancel()

    asyncio.run(scenario())


def test_spice_run_on_given_netlist() -> None:
    from anvil_circuits import spice
    try:
        spice.ngspice_cmd()
    except spice.SpiceError:
        import pytest
        pytest.skip("ngspice not installed")
    rc = "* rc\nV1 /in GND DC 5\nR1 /in /out 1k\nRL /out GND 10k\n"

    async def scenario() -> None:
        srv = asyncio.create_task(run(port=(port := my_port())))
        await asyncio.sleep(0.3)
        try:
            async with connect(f"ws://127.0.0.1:{port}") as ws:
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "spice.run",
                                          "params": {"analysis": {"kind": "op"}, "netlist": rc}}))
                started = None
                done = None
                while done is None:
                    m = json.loads(await asyncio.wait_for(ws.recv(), 10))
                    if m.get("id") == 1:
                        started = m["result"]
                    elif m.get("method") == "spice.done":
                        done = m["params"]
                assert started and started["started"] and done["status"] == "ok"
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "spice.result",
                                          "params": {"run_id": done["run_id"]}}))
                r = json.loads(await ws.recv())["result"]
                assert abs(r["vectors"]["v(/out)"][0] - 50 / 11) < 1e-9
                assert r["power"]["balance"]["ok"]
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": 3, "method": "spice.run",
                                          "params": {"analysis": {"kind": "tran"}, "netlist": rc}}))
                r = json.loads(await ws.recv())
                assert r["error"]["data"]["kind"] == "validation"
        finally:
            srv.cancel()

    asyncio.run(scenario())


def test_sessions_are_isolated(fixture_project, tmp_path) -> None:
    """The app and the agent share circuitsd: one opening a project or running a
    simulation must not switch or stop the other's."""
    import shutil as sh
    from anvil_circuits import firmware
    try:
        firmware.arduino_cli()
    except firmware.FirmwareError:
        import pytest
        pytest.skip("arduino-cli not installed")
    pa, pb = tmp_path / "a", tmp_path / "b"
    sh.copytree(fixture_project("pic_programmer"), pa)
    sh.copytree(fixture_project("pic_programmer"), pb)
    blink = ("void setup(){pinMode(13,OUTPUT);Serial.begin(115200);}\n"
             "void loop(){digitalWrite(13,HIGH);Serial.println(\"on\");delay(200);"
             "digitalWrite(13,LOW);delay(200);}\n")

    async def scenario() -> None:
        srv = asyncio.create_task(run(port=(port := my_port())))
        await asyncio.sleep(0.3)
        try:
            async with connect(f"ws://127.0.0.1:{port}") as a, connect(f"ws://127.0.0.1:{port}") as b:
                seq = {"n": 0}
                inbox: dict = {a: [], b: []}

                async def call(ws, m: str, **p: object) -> dict:
                    seq["n"] += 1
                    i = seq["n"]
                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": i, "method": m, "params": p}))
                    while True:
                        r = json.loads(await asyncio.wait_for(ws.recv(), 120))
                        if r.get("id") == i:
                            return r
                        inbox[ws].append(r)

                assert (await call(a, "project.open", path=str(pa)))["result"]["root"] == str(pa)
                assert (await call(b, "project.open", path=str(pb)))["result"]["root"] == str(pb)
                assert (await call(a, "project.get"))["result"]["root"] == str(pa)
                for ws in (a, b):
                    await call(ws, "wiring.op", op="part.add", part={"id": "uno", "type": "wokwi-arduino-uno"})
                    await call(ws, "fw.write", name="blink", file="blink.ino", text=blink)
                await call(a, "sim.start", firmware="blink")
                r = (await call(b, "sim.script", firmware="blink", seconds=0.5))["result"]
                assert r["t_sim"] >= 0.5
                # A's run survived B's script and its frames went to A only
                r = (await call(a, "sim.expect", serial="on", timeout_s=2))["result"]
                assert r["passed"]
                b_frames = [m for m in inbox[b] if m.get("method") == "sim.frame"]
                a_frames = [m for m in inbox[a] if m.get("method") == "sim.frame"]
                assert a_frames and all(m["params"]["run_id"] != a_frames[0]["params"]["run_id"]
                                        for m in b_frames)
                await call(a, "sim.stop")
                # a file change notifies only the session that has that project open
                inbox[a].clear(); inbox[b].clear()
                f = pb / "pic_programmer.kicad_pcb"
                f.write_text(f.read_text().replace('(property "Reference" "R1"',
                                                   '(property "Reference" "R9"', 1))
                # B may still get trailing frames of its own (stopped) script first
                msg = {}
                for _ in range(50):
                    msg = json.loads(await asyncio.wait_for(b.recv(), 5))
                    if msg.get("method") != "sim.frame":
                        break
                assert msg.get("method") == "doc.changed", msg
                await asyncio.sleep(1.0)
                await call(a, "project.get")
                assert not [m for m in inbox[a] if m.get("method") == "doc.changed"]
        finally:
            srv.cancel()

    asyncio.run(scenario())


def test_hello_reports_contract_revision() -> None:
    """Clients compare this against CONTRACT.md's status lines (agreed vs shipped)."""
    async def scenario() -> None:
        srv = asyncio.create_task(run(port=(port := my_port())))
        await asyncio.sleep(0.3)
        try:
            async with connect(f"ws://127.0.0.1:{port}") as ws:
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "circuits.hello",
                                          "params": {"client": "test"}}))
                r = json.loads(await ws.recv())["result"]
                assert r["contract"] == "r53" and r["sections"] == [40]
        finally:
            srv.cancel()

    asyncio.run(scenario())
