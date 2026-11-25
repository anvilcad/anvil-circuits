"""Firmware sources and builds: `firmware/<name>/<name>.ino` in the project.

Builds use arduino-cli (installed by scripts/tools.sh under
$ANVIL_CIRCUITS_HOME/arduino), run under a memory cap. Its JSON output carries
the compiler's diagnostics with file, line and column, which the app shows as
clickable errors and the agent uses to fix its own code.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from . import limits
from .paths import home

_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_FILE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
FQBN = {"wokwi-arduino-uno": "arduino:avr:uno", "wokwi-arduino-nano": "arduino:avr:nano",
        # earlephilhower's arduino-pico core (scripts/tools.sh install pico_arduino).
        # Its Serial is USB CDC, which the emulated Pico provides; Serial1 is UART0.
        "wokwi-pi-pico": "rp2040:rp2040:rpipico"}
IMAGE = {"wokwi-arduino-uno": "hex", "wokwi-arduino-nano": "hex", "wokwi-pi-pico": "uf2"}
# Boards whose "firmware" is stock MicroPython plus the user's main.py
MICROPYTHON = {"wokwi-pi-pico": "micropython-rpi-pico-1.29.0.uf2",
               "wokwi-esp32-devkit": "micropython-esp32-1.29.0.bin"}


class FirmwareError(ValueError):
    """Bad name, missing file, or no toolchain."""


def arduino_cli() -> tuple[str, dict[str, str]]:
    d = home() / "arduino"
    exe = d / "bin" / "arduino-cli"
    if not exe.exists():
        found = shutil.which("arduino-cli")
        if not found:
            raise FirmwareError("arduino-cli not installed: scripts/tools.sh install arduino")
        return found, dict(os.environ)
    env = dict(os.environ, ARDUINO_DIRECTORIES_DATA=str(d / "data"),
               ARDUINO_DIRECTORIES_USER=str(d / "user"),
               ARDUINO_DIRECTORIES_DOWNLOADS=str(home() / "cache" / "arduino"))
    return str(exe), env


def _dir(root: Path, name: str) -> Path:
    if not _NAME.match(name):
        raise FirmwareError(f"bad firmware name {name!r}")
    return root / "firmware" / name


def list_all(root: Path) -> list[dict[str, Any]]:
    base = root / "firmware"
    if not base.is_dir():
        return []
    return [{"name": d.name, "files": sorted(f.name for f in d.iterdir() if f.is_file())}
            for d in sorted(base.iterdir()) if d.is_dir()]


def read(root: Path, name: str, file: str) -> str:
    if not _FILE.match(file):
        raise FirmwareError(f"bad file name {file!r}")
    p = _dir(root, name) / file
    if not p.exists():
        raise FirmwareError(f"no file {name}/{file}")
    return p.read_text()


def write(root: Path, name: str, file: str, text: str) -> dict[str, Any]:
    if not _FILE.match(file):
        raise FirmwareError(f"bad file name {file!r}")
    d = _dir(root, name)
    d.mkdir(parents=True, exist_ok=True)
    (d / file).write_text(text)
    return {"name": name, "file": file, "bytes": len(text.encode())}


def _build_micropython(src: Path, name: str, board: str) -> dict[str, Any]:
    """No compiler: check main.py's syntax with CPython (a screen, not a verdict:
    MicroPython accepts a subset and a few extras) and point at the stock UF2."""
    main = src / "main.py"
    if not main.exists():
        raise FirmwareError(f"firmware/{name}/main.py missing (MicroPython boards run main.py)")
    uf2 = home() / "firmware" / MICROPYTHON[board]
    if not uf2.exists():
        raise FirmwareError(f"{uf2.name} not installed: scripts/tools.sh install firmware")
    try:
        compile(main.read_text(), "main.py", "exec")
    except SyntaxError as e:
        return {"ok": False, "log": str(e), "diagnostics": [{
            "file": "main.py", "line": e.lineno, "col": e.offset, "severity": "ERROR",
            "msg": e.msg}]}
    return {"ok": True, "log": "", "diagnostics": [], "image": str(uf2), "script": "main.py",
            "kind": "micropython"}


def kind(root: Path, name: str, board: str) -> str:
    """'micropython' or 'arduino', from what the firmware folder holds. The Pico takes
    either: a <name>.ino sketch builds with arduino-pico, a main.py runs on MicroPython."""
    src = _dir(root, name)
    ino, py = (src / f"{name}.ino").exists(), (src / "main.py").exists()
    if board in MICROPYTHON and (py and not ino or board not in FQBN):
        return "micropython"
    if board in FQBN:
        return "arduino"
    raise FirmwareError(f"no toolchain for {board}; builds for {sorted(FQBN)} (Arduino) and "
                        f"{sorted(MICROPYTHON)} (MicroPython main.py)")


def image_path(root: Path, name: str, board: str) -> Path:
    return root / ".anvil-circuits" / "build" / name / f"{name}.ino.{IMAGE[board]}"


def build(root: Path, name: str, board: str = "wokwi-arduino-uno") -> dict[str, Any]:
    src = _dir(root, name)
    if kind(root, name, board) == "micropython":
        return _build_micropython(src, name, board)
    if not (src / f"{name}.ino").exists():
        alt = " or main.py (MicroPython)" if board in MICROPYTHON else ""
        raise FirmwareError(f"firmware/{name}/{name}.ino missing{alt} (arduino-cli needs the "
                            "sketch file to match its folder)")
    fqbn = FQBN[board]
    out = root / ".anvil-circuits" / "build" / name
    out.mkdir(parents=True, exist_ok=True)
    exe, env = arduino_cli()
    cmd = limits.capped([exe, "compile", "-b", fqbn, "--format", "json", "--output-dir", str(out),
                         str(src)], limits.KICAD_MEMORY)
    p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=600)
    try:
        rep = json.loads(p.stdout)
    except json.JSONDecodeError:
        rep = {}
    br = rep.get("builder_result", {}) if isinstance(rep, dict) else {}
    diags = []
    for d in br.get("diagnostics", []) or []:
        f = d.get("file", "")
        diags.append({"file": os.path.relpath(f, src) if f.startswith(str(src)) else f,
                      "line": d.get("line"), "col": d.get("column"),
                      "severity": d.get("severity"), "msg": d.get("message")})
    ok = p.returncode == 0 and rep.get("success", True)
    res: dict[str, Any] = {"ok": bool(ok), "diagnostics": diags,
                           "log": (rep.get("compiler_err") or p.stderr or "")[-4000:]}
    if not ok and "rp2040:rp2040" in fqbn and "platform not installed" in res["log"].lower():
        res["log"] = ("The Arduino core for the Pico is not installed: run "
                      "`scripts/tools.sh install pico_arduino` in the anvil-circuits checkout, "
                      "or use a MicroPython main.py.\n" + res["log"])
    if ok:
        img = image_path(root, name, board)
        res[IMAGE[board]] = str(img.relative_to(root))
        res["kind"] = "arduino"
        res["size"] = {s["name"]: s.get("size") for s in br.get("executable_sections_size") or []}
    return res
