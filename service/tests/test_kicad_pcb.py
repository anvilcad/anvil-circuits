from __future__ import annotations

import json
import math

from anvil_circuits.kicad_pcb import read_board, rotate

from .conftest import DATA


def test_rotate_is_screen_ccw_with_y_down() -> None:
    # 90 deg CCW on screen (Y down) moves +x to -y (up)
    x, y = rotate((1.0, 0.0), 90)
    assert math.isclose(x, 0.0, abs_tol=1e-12) and math.isclose(y, -1.0)


def test_pads_match_pcbnew(fixture_project) -> None:
    """Every pad position and net agrees with pcbnew (oracle dumped once, data/)."""
    b = read_board(fixture_project("pic_programmer") / "pic_programmer.kicad_pcb")
    oracle = json.loads((DATA / "pic_programmer.pcbnew_pads.json").read_text())
    n = 0
    for fp in b.footprints:
        for p in fp["pads"]:
            d = min(math.dist(p["xy"], (x, y)) for num, x, y, net in oracle[fp["id"]]
                    if num == p["num"] and net == p["net"])
            assert d < 1e-6, (fp["id"], p["num"], d)
            n += 1
    assert n == 247


def test_board_shape(fixture_project) -> None:
    b = read_board(fixture_project("pic_programmer") / "pic_programmer.kicad_pcb")
    h = b.hitmap()
    assert b.thickness_mm == 1.6 and b.copper_layers == ["F.Cu", "B.Cu"]
    assert h["bbox"] == [73.66, 40.64, 233.68, 139.7]
    assert len(b.footprints) == 63 and len(b.tracks) == 370
    c1 = next(f for f in b.footprints if f["id"] == "C1")
    assert c1["bbox_source"] == "courtyard"
