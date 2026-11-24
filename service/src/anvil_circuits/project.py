"""A circuits project: a directory holding one KiCad project, plus our own files.

```
<dir>/
  <name>.kicad_pro, <name>.kicad_sch (+ sub-sheets), <name>.kicad_pcb   KiCad owns these
  wiring/*.wiring.json        Run-stage diagrams (we own)
  firmware/<name>/            sketches (we own)
  .anvil-circuits/cache/      derived data, safe to delete
```

Derived data (netlist, SVGs) is cached by a hash of the files it came from,
because every KiCad call is slow (0.5-15 s measured on a loaded box) and,
when run from an unextracted AppImage, memory-hungry. Parsing our own way is
fast (2-60 ms per sheet), so hit-maps are not cached.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import kicad
from .kicad_pcb import read_board
from .kicad_sch import read_sheet


class ProjectError(Exception):
    """The directory is not a usable circuits project."""


def _digest(paths: list[Path]) -> str:
    h = hashlib.sha256()
    for p in sorted(paths):
        h.update(str(p.name).encode())
        h.update(p.read_bytes())
    return h.hexdigest()[:16]


@dataclass
class Project:
    root: Path
    name: str
    _mtimes: dict[str, float] = field(default_factory=dict)
    _last_refs: dict[str, set[str]] = field(default_factory=dict)

    @classmethod
    def open(cls, path: str | Path) -> Project:
        p = Path(path).expanduser().resolve()
        if p.is_file():
            p = p.parent
        pros = sorted(p.glob("*.kicad_pro"))
        if not pros:
            raise ProjectError(f"no .kicad_pro in {p}")
        if len(pros) > 1:
            raise ProjectError(f"several .kicad_pro in {p}: {[x.name for x in pros]}; "
                               "open the one you mean by its file path")
        proj = cls(p, pros[0].stem)
        proj.changed()  # prime the watcher
        return proj

    @classmethod
    def open_file(cls, pro: str | Path) -> Project:
        pro = Path(pro).expanduser().resolve()
        if pro.suffix != ".kicad_pro":
            return cls.open(pro)
        proj = cls(pro.parent, pro.stem)
        proj.changed()
        return proj

    # -- files -------------------------------------------------------------
    @property
    def schematic(self) -> Path:
        return self.root / f"{self.name}.kicad_sch"

    @property
    def board(self) -> Path:
        return self.root / f"{self.name}.kicad_pcb"

    def sheet_files(self) -> list[Path]:
        """Root sheet first, then sub-sheets reachable from it (depth first)."""
        seen: list[Path] = []
        todo = [self.schematic] if self.schematic.exists() else []
        while todo:
            f = todo.pop(0)
            if f in seen or not f.exists():
                continue
            seen.append(f)
            todo += [f.parent / s["file"] for s in read_sheet(f).sheets if s["file"]]
        return seen

    def cache_dir(self) -> Path:
        d = self.root / ".anvil-circuits" / "cache"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def info(self) -> dict[str, Any]:
        return {
            "root": str(self.root), "name": self.name,
            "schematic": self.schematic.name if self.schematic.exists() else None,
            "sheets": [str(f.relative_to(self.root)) for f in self.sheet_files()],
            "board": self.board.name if self.board.exists() else None,
        }

    # -- derived, cached ---------------------------------------------------
    def _cached(self, kind: str, sources: list[Path], make: Any) -> Any:
        key = f"{kind}-{_digest(sources)}.json"
        path = self.cache_dir() / key
        if path.exists():
            return json.loads(path.read_text())
        data = make()
        fd, tmp = tempfile.mkstemp(dir=self.cache_dir())
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
        for old in self.cache_dir().glob(f"{kind}-*.json"):
            if old.name != key:
                old.unlink(missing_ok=True)
        return data

    def netlist(self) -> kicad.Netlist:
        def make() -> dict[str, Any]:
            nl = kicad.netlist(self.schematic)
            return {"pins": [[r, p, n] for (r, p), n in nl.pin_nets.items()],
                    "nets": nl.nets, "components": nl.components}
        d = self._cached("netlist", self.sheet_files(), make)
        return kicad.Netlist({(r, p): n for r, p, n in d["pins"]},
                             {k: [tuple(x) for x in v] for k, v in d["nets"].items()},
                             d["components"])

    def spice_netlist(self) -> str:
        """KiCad's SPICE netlist of the schematic (uses the symbols' Sim.* fields)."""
        def make() -> dict[str, str]:
            with tempfile.TemporaryDirectory(prefix="ac-cir-") as d:
                out = Path(d) / "c.cir"
                kicad.run(["sch", "export", "netlist", "--format", "spice", "-o", str(out),
                           str(self.schematic)])
                return {"cir": out.read_text()}
        return str(self._cached("spice", self.sheet_files(), make)["cir"])

    def sheet_svg(self, sheet: str) -> str:
        f = self.root / sheet
        def make() -> dict[str, str]:
            with tempfile.TemporaryDirectory(prefix="ac-svg-") as d:
                kicad.run(["sch", "export", "svg", "--exclude-drawing-sheet", "-o", d,
                           str(self.schematic)])
                return {p.name: p.read_text() for p in Path(d).glob("*.svg")}
        svgs = self._cached("sch-svg", self.sheet_files(), make)
        # kicad-cli names sub-sheet SVGs <project>-<sheet file stem>.svg
        want = f"{self.name}.svg" if f == self.schematic else f"{self.name}-{f.stem}.svg"
        if want not in svgs:
            raise ProjectError(f"no SVG for {sheet}; have {sorted(svgs)}")
        return str(svgs[want])

    def board_svg(self, layers: list[str]) -> str:
        def make() -> dict[str, str]:
            with tempfile.TemporaryDirectory(prefix="ac-svg-") as d:
                out = Path(d) / "board.svg"
                kicad.run(["pcb", "export", "svg", "--mode-single", "--exclude-drawing-sheet",
                           "-l", ",".join(layers), "-o", str(out), str(self.board)])
                return {"svg": out.read_text()}
        return str(self._cached("pcb-svg-" + "_".join(layers).replace(".", ""), [self.board],
                                make)["svg"])

    # -- views -------------------------------------------------------------
    def sheet_hitmap(self, sheet: str, nets: bool = True) -> dict[str, Any]:
        f = (self.root / sheet).resolve()
        if f not in self.sheet_files():
            raise ProjectError(f"{sheet} is not a sheet of {self.name}")
        pin_nets = self.netlist().pin_nets if nets else None
        return read_sheet(f, pin_nets, self.name).hitmap()

    def board_hitmap(self) -> dict[str, Any]:
        if not self.board.exists():
            raise ProjectError(f"{self.name} has no board")
        return read_board(self.board).hitmap()

    # -- watching ----------------------------------------------------------
    def changed(self) -> list[dict[str, Any]]:
        """Poll mtimes; for each changed KiCad file, say which refs appeared or vanished.

        Polling (every 0.5 s by the server) instead of inotify keeps this
        dependency-free and works on every filesystem, including the NTFS
        and loop mounts on archserver.
        """
        files = self.sheet_files() + ([self.board] if self.board.exists() else [])
        events: list[dict[str, Any]] = []
        for f in files:
            key = str(f.relative_to(self.root))
            m = f.stat().st_mtime
            if self._mtimes.get(key) == m:
                continue
            first = key not in self._mtimes
            self._mtimes[key] = m
            try:
                refs = ({x["id"] for x in read_sheet(f, project=self.name).symbols} if f.suffix == ".kicad_sch"
                        else {x["id"] for x in read_board(f).footprints})
            except Exception as exc:  # a half-written save; the next poll retries
                self._mtimes.pop(key, None)
                events.append({"file": key, "kind": "unreadable", "detail": str(exc)})
                continue
            old = self._last_refs.get(key, set())
            self._last_refs[key] = refs
            if not first:
                events.append({"file": key, "kind": f.suffix[1:],
                               "added": sorted(refs - old), "removed": sorted(old - refs)})
        return events
