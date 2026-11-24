from __future__ import annotations

import asyncio
import json
import shutil

from websockets.asyncio.client import connect

from anvil_circuits.server import run


def test_open_views_and_watch(fixture_project, tmp_path) -> None:
    proj = tmp_path / "p"
    shutil.copytree(fixture_project("pic_programmer"), proj)

    async def scenario() -> None:
        srv = asyncio.create_task(run(port=7893))
        await asyncio.sleep(0.3)
        try:
            async with connect("ws://127.0.0.1:7893", max_size=2**26) as ws:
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
        srv = asyncio.create_task(run(port=7894))
        await asyncio.sleep(0.3)
        try:
            async with connect("ws://127.0.0.1:7894") as ws:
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
