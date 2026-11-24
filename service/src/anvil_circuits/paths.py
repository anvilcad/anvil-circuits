"""Where anvil-circuits keeps its tools (KiCad AppImage, emulators, caches).

`$ANVIL_CIRCUITS_HOME`, else `$XDG_DATA_HOME/anvil-circuits`. User projects
never live here, so `ownbox remove` can delete it without losing work.
"""

from __future__ import annotations

import os
from pathlib import Path


def home() -> Path:
    env = os.environ.get("ANVIL_CIRCUITS_HOME")
    if env:
        return Path(env)
    xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(xdg) / "anvil-circuits"


def cache() -> Path:
    p = home() / "cache"
    p.mkdir(parents=True, exist_ok=True)
    return p
