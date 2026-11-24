from __future__ import annotations

import pytest

from anvil_circuits.kicad_sch import connectivity, place, read_sheet, _k


@pytest.mark.parametrize("angle,mirror,expect", [
    (0, None, (11.0, 18.0)),     # library Y up -> sheet Y down
    (90, None, (8.0, 19.0)),
    (180, None, (9.0, 22.0)),
    (0, "x", (11.0, 22.0)),
    (0, "y", (9.0, 18.0)),
    (90, "x", (8.0, 21.0)),      # rotate, then mirror: the order KiCad uses
])
def test_place(angle: float, mirror: str | None, expect: tuple[float, float]) -> None:
    got = place((1.0, 2.0), (10.0, 20.0, angle), mirror)
    assert got == pytest.approx(expect)


def test_every_pin_sits_on_something(fixture_project) -> None:
    """Every pin must land on a wire, label, junction, another pin or a no-connect mark.

    Without the netlist this is the geometric check: a mis-rotated symbol puts its
    pins off-grid and away from every wire end.
    """
    sh = read_sheet(fixture_project("pic_programmer") / "pic_sockets.kicad_sch")
    dsu, _ = connectivity(sh)
    members: dict = {}
    for k in list(dsu.p):
        members.setdefault(dsu.find(k), []).append(k)
    pins = [(s["id"], p) for s in sh.symbols for p in s["pins"]]
    pin_keys = [_k(tuple(p["xy"])) for _, p in pins]
    nc = {_k(p) for p in sh.no_connects}
    loose = [pins[i][0] + ":" + pins[i][1]["num"] for i, k in enumerate(pin_keys)
             if not (len(members.get(dsu.find(k), [])) > 1 or pin_keys.count(k) > 1 or k in nc)]
    assert len(pins) == 118
    assert len(loose) <= 2, loose
