"""Memory caps for the heavy child processes (KiCad, ngspice, QEMU).

The box this runs on is shared with other heavy jobs, so every child that
can grow (a big board export, a long transient, an emulator) runs in its own
systemd user scope with a hard memory limit and no swap. If systemd-run is
not available (another distro, a container), the command runs uncapped and
`capped()` says so once on stderr rather than failing.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

KICAD_MEMORY = os.environ.get("ANVIL_CIRCUITS_KICAD_MEM", "2G")
SPICE_MEMORY = os.environ.get("ANVIL_CIRCUITS_SPICE_MEM", "1G")
EMULATOR_MEMORY = os.environ.get("ANVIL_CIRCUITS_EMU_MEM", "1G")

_available: bool | None = None


def _systemd_ok() -> bool:
    global _available
    if _available is None:
        exe = shutil.which("systemd-run")
        _available = bool(exe) and subprocess.run(
            ["systemctl", "--user", "is-system-running"], capture_output=True, text=True
        ).stdout.strip() in ("running", "degraded")
        if not _available:
            print("anvil-circuits: systemd-run --user unavailable; child processes run "
                  "without a memory cap", file=sys.stderr)
    return _available


def capped(cmd: list[str], memory: str) -> list[str]:
    if os.environ.get("ANVIL_CIRCUITS_NO_CAP") or not _systemd_ok():
        return cmd
    return ["systemd-run", "--user", "--scope", "--quiet", "--collect",
            "-p", f"MemoryMax={memory}", "-p", "MemorySwapMax=0", "--"] + cmd
