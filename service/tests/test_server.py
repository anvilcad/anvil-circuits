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
