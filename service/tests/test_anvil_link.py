"""Board -> anvil parts, power -> heat, temperatures back, against a real engine.

Needs an anvil engine with link support and max(field, part) in study equations
(contract sections 40 and 50, engine 520afaa or later) at $ANVIL_CIRCUITS_TEST_ENGINE, e.g. ws://127.0.0.1:7978, started from a
pinned copy of anvil, never the shared one: the test calls project.new on it.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path

import pytest
from websockets.asyncio.client import connect

from anvil_circuits import anvil_link
from anvil_circuits.server import run

ENGINE = os.environ.get("ANVIL_CIRCUITS_TEST_ENGINE")
HEATER = Path(__file__).resolve().parents[2] / "examples" / "heater"
pytestmark = pytest.mark.skipif(not ENGINE, reason="set ANVIL_CIRCUITS_TEST_ENGINE to a private engine")


def test_plan_geometry_is_on_the_board() -> None:
    pt = {"components": {"R5": {"P_W": 1.4, "basis": "run"}, "A1/LM1117": {"P_W": 0.3, "basis": "estimate"},
                         "A1/ATmega328P": {"P_W": 0.07, "basis": "estimate"}, "R1": {"P_W": 1e-5, "basis": "run"}}}
    pl = anvil_link.plan(HEATER / "heater.kicad_pcb", "h", pt)
    assert [x["id"] for x in pl.parts] == ["h_pcb", "h_A1", "h_R5"]
    assert pl.parameters["P_h_A1"]["value"] == "0.37 W"  # module parts summed
    assert "R1" in pl.skipped
    # outline counter-clockwise (a clockwise one extrudes down, off the parts)
    ring = [[float(v.split()[0]) for v in p] for p in pl.parts[0]["features"][0]["shapes"][0]["points"]]
    area2 = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:] + ring[:1]))
    assert area2 > 0


def test_push_solve_temperatures(tmp_path) -> None:
    proj = tmp_path / "heater"
    shutil.copytree(HEATER, proj, ignore=shutil.ignore_patterns(".anvil-circuits"))

    async def scenario() -> None:
        async with anvil_link.Engine(ENGINE) as e:
            await e.call("project.new", name="circuits-link-test")
        srv = asyncio.create_task(run(port=7890))
        await asyncio.sleep(0.3)
        try:
            async with connect("ws://127.0.0.1:7890", max_size=2**27) as ws:
                n = 0

                async def call(m: str, **p: object) -> dict:
                    nonlocal n
                    n += 1
                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": n, "method": m, "params": p}))
                    while True:
                        r = json.loads(await asyncio.wait_for(ws.recv(), 600))
                        if r.get("id") == n:
                            assert "error" not in r, r
                            return r["result"]

                kw = dict(source="run", duty={"9": 0.46, "13": 0.46}, supplies={"+12V": 12},
                          board_supply_net="+12V", engine=ENGINE)
                await call("project.open", path=str(proj / "heater.kicad_pro"))
                pl = await call("link.plan", link_id="heater", include=["Q1", "TH1"], **kw)
                assert {x["id"] for x in pl["parts"]} == {"heater_pcb", "heater_A1", "heater_Q1",
                                                          "heater_R5", "heater_TH1"}
                r = await call("link.push", link_id="heater", include=["Q1", "TH1"], **kw)
                assert "part:heater_R5" in r["update"]["added"]
                r2 = await call("link.push", link_id="heater", include=["Q1", "TH1"], **kw)
                assert r2["update"]["added"] == [] and r2["update"]["changed"] == []  # idempotent
                tpl = await call("link.study_template", link_id="heater", include=["Q1", "TH1"], **kw)
            async with anvil_link.Engine(ENGINE) as e:
                for reg in tpl["regions"]:
                    await e.call("region.set", **reg)
                await e.call("study.put", study=tpl["study"])
                await e.call("study.solve", id=tpl["study"]["id"])
                assert await e.wait_done(tpl["study"]["id"]) == "ok"
            async with connect("ws://127.0.0.1:7890", max_size=2**27) as ws:
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "project.open",
                                          "params": {"path": str(proj / "heater.kicad_pro")}}))
                await ws.recv()
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "link.temperatures",
                                          "params": {"link_id": "heater", "study": "heater-heat",
                                                     "engine": ENGINE, "sensor": "TH1", "heater": "R5",
                                                     **{k: v for k, v in kw.items() if k != "engine"}}}))
                t = json.loads(await ws.recv())["result"]
                # a KiCad save that changes the board makes the link stale in anvil
                b = proj / "heater.kicad_pcb"
                b.write_text(b.read_text().replace('(property "Reference" "R1"',
                                                   '(property "Reference" "R11"', 1))
                seen = set()
                for _ in range(40):
                    m = json.loads(await asyncio.wait_for(ws.recv(), 10))
                    seen.add(m.get("method"))
                    if m.get("method") == "link.stale":
                        break
                assert "link.stale" in seen, seen
            async with anvil_link.Engine(ENGINE) as e:
                assert (await e.call("link.get", id="heater"))["link"]["status"] == "stale"
            c = t["components"]
            energy = next(x for x in t["checks"] if x["name"] == "energy_balance")
            assert energy["status"] == "pass"
            # physical sanity: the heater is the hottest part, the NTC beside it is
            # warmed through the board, the MOSFET (0.6 mW) stays near ambient
            assert c["R5"]["T_mean_C"] > c["TH1"]["T_mean_C"] > c["Q1"]["T_mean_C"] > 25
            assert c["TH1"]["T_mean_C"] > 30, "no heat reached the NTC through the board"
            for ref in ("R5", "TH1", "Q1", "A1"):
                assert c[ref]["T_max_C"] >= c[ref]["T_mean_C"], (ref, c[ref])
            assert t["run_stage"]["value"] > 0
        finally:
            srv.cancel()

    asyncio.run(scenario())


def test_link_calls_refuse_unknown_params_instead_of_crashing(tmp_path) -> None:
    """link.plan {engine} crashed inside power.table (reported by anvil-ba); unknown
    keys are now a validation error and engine is accepted by every link call."""
    proj = tmp_path / "heater"
    shutil.copytree(HEATER, proj, ignore=shutil.ignore_patterns(".anvil-circuits"))

    async def scenario() -> None:
        srv = asyncio.create_task(run(port=7889))
        await asyncio.sleep(0.3)
        try:
            async with connect("ws://127.0.0.1:7889", max_size=2**27) as ws:
                async def call(i: int, m: str, **p: object) -> dict:
                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": i, "method": m, "params": p}))
                    while True:
                        r = json.loads(await asyncio.wait_for(ws.recv(), 120))
                        if r.get("id") == i:
                            return r
                await call(1, "project.open", path=str(proj / "heater.kicad_pro"))
                ok = await call(2, "link.plan", link_id="h", engine=ENGINE, source="estimate",
                                supplies={"+12V": 12}, board_supply_net="+12V")
                assert "result" in ok, ok
                bad = await call(3, "link.plan", link_id="h", bogus=1, source="estimate")
                assert bad["error"]["data"]["kind"] == "validation" and "bogus" in bad["error"]["message"]
        finally:
            srv.cancel()

    asyncio.run(scenario())
