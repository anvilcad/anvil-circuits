from __future__ import annotations

import math

import pytest

from anvil_circuits import spice

from .conftest import DATA

try:
    spice.ngspice_cmd()
except spice.SpiceError:
    pytest.skip("ngspice not installed", allow_module_level=True)

RC = """* RC low-pass with load
V1 /in GND DC 5 AC 1
R1 /in /out 1k
C1 /out GND 1u
RL /out GND 10k
"""


def test_dc_power_matches_hand_calculation() -> None:
    p = spice.prepare(RC, [".op"])
    plots, _ = spice.run(p)
    s = spice.summarise(plots[-1], p)
    vout = 5 * 10 / 11
    assert s["devices"]["R1"]["avg_W"] == pytest.approx((5 - vout) ** 2 / 1e3, rel=1e-6)
    assert s["devices"]["RL"]["avg_W"] == pytest.approx(vout**2 / 1e4, rel=1e-6)
    assert s["devices"]["V1"]["avg_W"] == pytest.approx(-5 * 5 / 11e3, rel=1e-6)
    assert s["balance"]["ok"]


def test_ac_corner_matches_thevenin() -> None:
    p = spice.prepare(RC, [".ac dec 200 10 10k"])
    plots, _ = spice.run(p)
    v = spice.vectors_for_kicad(plots[-1], p)
    f = [x.real for x in plots[-1].vectors["frequency"]]  # type: ignore[union-attr]
    mag = v["v(/out)"]["mag"]
    target = 1 / math.sqrt(2)  # -3 dB absolute
    i = next(k for k in range(len(mag)) if mag[k] < target)
    # log-interpolate the crossing
    f3 = f[i - 1] * (f[i] / f[i - 1]) ** ((mag[i - 1] - target) / (mag[i - 1] - mag[i]))
    rth, g0 = 1e3 * 1e4 / 11e3, 10 / 11
    fc = 1 / (2 * math.pi * rth * 1e-6)
    expect = fc * math.sqrt((g0 / target) ** 2 - 1)
    assert f3 == pytest.approx(expect, rel=2e-3)  # 141.02 Hz


def test_power_balance_closes_for_semiconductors() -> None:
    zoo = """* zoo
.model dmod D(IS=1e-14)
.model qn NPN(BF=100)
.model nm NMOS(VTO=1 KP=1e-4)
V1 vcc 0 5
R1 vcc b 100k
Q1 c b 0 qn
RC vcc c 1k
D1 vcc d dmod
RD d 0 1k
M1 md g 0 0 nm
VG g 0 3
RM vcc md 1k
"""
    for an in ([".op"], [".tran 1u 1m"]):
        p = spice.prepare(zoo, an)
        plots, _ = spice.run(p)
        s = spice.summarise(plots[-1], p)
        assert s["balance"]["ok"], s["balance"]
        assert not s["not_computed"]
        # diode: Vf * I, a few mW, not Va * I
        assert 2e-3 < s["devices"]["D1"]["avg_W"] < 4e-3


def test_kicad_netlist_names_and_diode_model() -> None:
    rect = """.title KiCad schematic
.include "diode.mod"
.tran 1u 10m

R1 /signal_in Net-_D1-A_ 1k
D1 Net-_D1-A_ /rect_out 1N4148
V1 /signal_in GND DC 0 SIN( 0 1 1k 0 0 0 ) AC 1
C1 /rect_out GND 100n
R2 /rect_out GND 100k
.end
"""
    p = spice.prepare(rect, [".tran 1u 10m"])
    assert ".tran 1u 10m" in p.text and p.text.count(".tran") == 1
    assert "/rect_out" not in p.text
    plots, _ = spice.run(p, cwd=DATA)
    s = spice.summarise(plots[-1], p, 5e-3, 10e-3)
    assert s["balance"]["ok"]
    assert s["devices"]["D1"]["avg_W"] == pytest.approx(2.18e-6, rel=0.02)
    assert "v(/rect_out)" in spice.vectors_for_kicad(plots[-1], p)


def test_control_blocks_are_refused() -> None:
    with pytest.raises(spice.SpiceError):
        spice.prepare("* t\nR1 a 0 1\n.control\nrun\n.endc\n", [".op"])


def test_xspice_code_models_load() -> None:
    """Digital and behavioural parts need the XSPICE code models (spinit)."""
    net = "* xspice\nV1 a 0 1\nR1 a 0 1k\nA1 a b amp\n.model amp gain(gain=2)\nR2 b 0 1k\n"
    p = spice.prepare(net, [".op"])
    plots, _ = spice.run(p)
    assert plots[-1].vectors["v(n2)"][0] == pytest.approx(2.0)
    s = spice.summarise(plots[-1], p)
    assert s["ideal"] == ["A1"] and s["balance"]["ok"] is None
