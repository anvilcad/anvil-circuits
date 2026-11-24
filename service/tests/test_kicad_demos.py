"""Our schematic reader against KiCad's own netlist, on every demo KiCad ships.

Opt-in (ANVIL_CIRCUITS_DEMO_SWEEP=1): it calls kicad-cli once per project,
about 30 s for the 35 KiCad 10 demos. Last full run 2026-11-24: 35 projects,
0 missing pins, 0 net conflicts, 0 unanchored pins. It found two real bugs:
mirror applied before rotation, and references taken from another
project's (instances) block in shared sheets.
"""

from __future__ import annotations

import collections
import os
from pathlib import Path

import pytest

from anvil_circuits import kicad
from anvil_circuits.kicad_sch import _k, connectivity, read_sheet
from anvil_circuits.paths import home
from anvil_circuits.project import Project

DEMOS = home() / "kicad" / "app" / "share" / "kicad" / "demos"
PROJECTS = sorted(p for p in DEMOS.rglob("*.kicad_pro") if p.with_suffix(".kicad_sch").exists()) \
    if DEMOS.exists() else []

pytestmark = pytest.mark.skipif(not os.environ.get("ANVIL_CIRCUITS_DEMO_SWEEP") or not PROJECTS,
                                reason="set ANVIL_CIRCUITS_DEMO_SWEEP=1 with KiCad installed")


@pytest.mark.parametrize("pro", PROJECTS, ids=lambda p: p.stem)
def test_reader_agrees_with_kicad(pro: Path) -> None:
    proj = Project.open_file(pro)
    nl = kicad.netlist(proj.schematic)
    sheets = [read_sheet(f, nl.pin_nets, proj.name) for f in proj.sheet_files()]
    found = {(r, p["num"]) for sh in sheets for s in sh.symbols
             for r in s["instances"] + [s["id"]] for p in s["pins"]}
    assert not [k for k in nl.pin_nets if k not in found], "pins KiCad has that we did not place"
    for sh in sheets:
        dsu, _ = connectivity(sh)
        groups: dict = collections.defaultdict(set)
        anchors = {_k(p) for p in sh.no_connects} | {_k(tuple(lb["xy"])) for lb in sh.labels} \
            | {_k(tuple(p["xy"])) for x in sh.sheets for p in x["pins"]}
        size = collections.Counter(dsu.find(k) for k in list(dsu.p))
        at_pin = collections.Counter(_k(tuple(p["xy"])) for s in sh.symbols for p in s["pins"])
        loose = []
        for s in sh.symbols:
            for p in s["pins"]:
                k = _k(tuple(p["xy"]))
                if p["net"]:
                    groups[dsu.find(k)].add(p["net"])
                if (s["kind"] == "part" and p["net"] and len(nl.nets.get(p["net"], [])) > 1
                        and p["type"] != "power_in"  # hidden power pins join by name
                        and size[dsu.find(k)] < 2 and at_pin[k] < 2 and k not in anchors):
                    loose.append(f"{s['id']}:{p['num']}")
        assert not [v for v in groups.values() if len(v) > 1], f"{sh.path.name}: merged nets"
        assert not loose, f"{sh.path.name}: connected pins touching nothing: {loose[:5]}"
