"""Running KiCad's command-line tool, and reading its netlist.

KiCad is found in this order:
1. ``$ANVIL_CIRCUITS_KICAD``: an AppRun, an AppImage, or a ``kicad-cli`` binary,
2. ``$ANVIL_CIRCUITS_HOME/kicad/cli.json``: what ``scripts/tools.sh`` chose. A
   system kicad-cli or Flatpak KiCad at least KICAD_MIN_VERSION that passes a
   netlist probe wins; otherwise the bundled, extracted AppImage,
2b. ``$ANVIL_CIRCUITS_HOME/kicad/app/AppRun`` (older installs without cli.json),
3. ``$ANVIL_CIRCUITS_HOME/kicad/KiCad.AppImage`` (not extracted; works, but each
   call mounts the image and the mount alone holds about 1 GB RSS),
4. ``kicad-cli`` on PATH.
AppRun and AppImage are called as ``AppRun kicad-cli ARGS``; they dispatch on
the first argument.

Every call runs under a memory cap (see ``limits.py``), because a large
board export can take a few hundred MB and the box is shared.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from . import limits, sexpr
from .paths import home

# kicad-cli logs harmless wx/debug lines to stderr on every call
_NOISE = re.compile(r"Debug: |schema file .* not found|Adding duplicate image handler")


class KiCadError(RuntimeError):
    """kicad-cli is missing or failed."""


def choice() -> dict[str, object] | None:
    """What scripts/tools.sh chose: {"kind": system|flatpak|bundled, "version", "cmd"}."""
    f = home() / "kicad" / "cli.json"
    try:
        return json.loads(f.read_text())
    except (OSError, ValueError):
        return None


def kicad_cli() -> list[str]:
    env = os.environ.get("ANVIL_CIRCUITS_KICAD")
    if env:
        c = Path(env)
        return [str(c)] if c.name.startswith("kicad-cli") else [str(c), "kicad-cli"]
    ch = choice()
    if ch and isinstance(ch.get("cmd"), list) and ch["cmd"]:
        return [str(x) for x in ch["cmd"]]  # type: ignore[union-attr]
    for c in (home() / "kicad" / "app" / "AppRun", home() / "kicad" / "KiCad.AppImage"):
        if c.is_file() and os.access(c, os.X_OK):
            return [str(c), "kicad-cli"]
    found = shutil.which("kicad-cli")
    if found:
        return [found]
    raise KiCadError("KiCad not found: set ANVIL_CIRCUITS_KICAD or run the ownbox setup")


def describe() -> str:
    """One line for status: which KiCad the service uses and why."""
    ch = choice()
    cmd = " ".join(kicad_cli())
    if ch:
        return f"{ch.get('kind')} {ch.get('version')} ({cmd})"
    return f"unrecorded ({cmd})"


def kicad_env() -> dict[str, str]:
    """Environment for our KiCad: its own config dir with the stock library tables.

    Headless KiCad has no global sym-lib-table/fp-lib-table until someone runs
    the GUI once, so every ERC warned "configuration does not include library
    'Device'". We give our install a private KICAD_CONFIG_HOME under the tool
    home, seeded from KiCad's template, so the user's own KiCad config (if any)
    is never touched.
    """
    env = dict(os.environ)
    share = home() / "kicad" / "app" / "share" / "kicad"
    ch = choice()
    # Only our bundled KiCad gets our private config and library paths; a system or
    # Flatpak KiCad must see the user's own config and libraries.
    if not share.is_dir() or (ch and ch.get("kind") != "bundled"):
        return env
    cfg = home() / "kicad" / "config"
    ver = cfg / "10.0"
    if not (ver / "sym-lib-table").exists():
        ver.mkdir(parents=True, exist_ok=True)
        for t in ("sym-lib-table", "fp-lib-table"):
            (ver / t).write_text((share / "template" / t).read_text())
    env.update({
        "KICAD_CONFIG_HOME": str(cfg),
        "KICAD10_SYMBOL_DIR": str(share / "symbols"),
        "KICAD10_FOOTPRINT_DIR": str(share / "footprints"),
        "KICAD10_3DMODEL_DIR": str(share / "3dmodels"),
        "KICAD10_TEMPLATE_DIR": str(share / "template"),
    })
    return env


def run(args: list[str], cwd: str | Path | None = None, timeout: float = 300,
        ok_codes: tuple[int, ...] = (0,)) -> str:
    """ok_codes: e.g. (0, 2) for STEP export, which exits 2 when 3D models are missing
    but still writes the file."""
    cmd = limits.capped(kicad_cli() + args, limits.KICAD_MEMORY)
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                       env=kicad_env())
    err = "\n".join(l for l in p.stderr.splitlines() if l.strip() and not _NOISE.search(l))
    if p.returncode not in ok_codes:
        raise KiCadError(f"kicad-cli {' '.join(args[:3])} failed ({p.returncode}): {err[-2000:]}")
    return p.stdout


def version() -> str:
    return run(["version"]).strip().splitlines()[-1]


@dataclass
class Netlist:
    pin_nets: dict[tuple[str, str], str]           # (ref, pin) -> net
    nets: dict[str, list[tuple[str, str]]]         # net -> [(ref, pin)]
    components: dict[str, dict[str, str]]          # ref -> {value, footprint, lib, sheet}


def parse_netlist(text: str) -> Netlist:
    root = sexpr.parse(text)
    pin_nets: dict[tuple[str, str], str] = {}
    nets: dict[str, list[tuple[str, str]]] = {}
    for net in sexpr.children(sexpr.child(root, "nets") or ["nets"], "net"):
        name = str(sexpr.value(net, "name", ""))
        nodes = [(str(sexpr.value(n, "ref")), str(sexpr.value(n, "pin")))
                 for n in sexpr.children(net, "node")]
        nets[name] = nodes
        for n in nodes:
            pin_nets[n] = name
    comps: dict[str, dict[str, str]] = {}
    for c in sexpr.children(sexpr.child(root, "components") or ["components"], "comp"):
        ls = sexpr.child(c, "libsource")
        sp = sexpr.child(c, "sheetpath")
        comps[str(sexpr.value(c, "ref"))] = {
            "value": str(sexpr.value(c, "value", "")),
            "footprint": str(sexpr.value(c, "footprint", "")),
            "lib": f"{sexpr.value(ls, 'lib', '')}:{sexpr.value(ls, 'part', '')}" if ls else "",
            "sheet": str(sexpr.value(sp, "names", "/")) if sp else "/",
        }
    return Netlist(pin_nets, nets, comps)


def netlist(schematic: str | Path) -> Netlist:
    with tempfile.TemporaryDirectory(prefix="ac-net-") as d:
        out = Path(d) / "net.kicad_net"
        run(["sch", "export", "netlist", "--format", "kicadsexpr", "-o", str(out), str(schematic)])
        return parse_netlist(out.read_text(encoding="utf-8"))
