from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from anvil_circuits import spice
from anvil_circuits.project import Project
from anvil_circuits.server import Service

HEATER = Path(__file__).resolve().parents[2] / "examples" / "heater" / "heater.kicad_pro"


def _svc() -> Service:
    try:
        spice.ngspice_cmd()
    except spice.SpiceError:
        pytest.skip("ngspice not installed")
    s = Service()
    s.project = Project.open_file(HEATER)
    return s


def test_estimate_leaves_switched_parts_off_worst_turns_them_on() -> None:
    s = _svc()
    kw = dict(supplies={"+12V": 12}, board_supply_net="+12V")
    est = asyncio.run(s.power_table(source="estimate", **kw))["components"]
    worst = asyncio.run(s.power_table(source="worst", **kw))["components"]
    assert est.get("R5", {"P_W": 0})["P_W"] < 1e-6           # MOSFET off: heater cold
    assert abs(worst["R5"]["P_W"] - 12**2 / 47) < 0.01        # fully on: 3.06 W
    assert worst["A1/LM1117IMPX-5.0"]["P_W"] > est["A1/LM1117IMPX-5.0"]["P_W"]


def test_bad_source_is_refused() -> None:
    s = _svc()
    from anvil_circuits.server import RpcError
    with pytest.raises(RpcError):
        asyncio.run(s.power_table(source="max"))
