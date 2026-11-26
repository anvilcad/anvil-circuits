from __future__ import annotations

import os
from pathlib import Path

import pytest

FIXTURES = Path(os.environ.get("ANVIL_CIRCUITS_FIXTURES",
                               Path(os.environ.get("ANVIL_CIRCUITS_HOME",
                                                   Path.home() / ".local/share/anvil-circuits"))
                               / "fixtures"))
DATA = Path(__file__).parent / "data"


@pytest.fixture
def fixture_project():
    """A KiCad demo project by name (KiCad's demos are not vendored in this repo)."""
    def get(name: str) -> Path:
        p = FIXTURES / name
        if not p.exists():
            pytest.skip(f"KiCad demo fixture {name} not installed under {FIXTURES}")
        return p
    return get


# manager-18's port allocation (2026-11-26): anvil-circuits-13's private engines and
# services use ONLY 17940-17949. 7878-7881 belong to the installed anvil (circuitsd is
# 7880, shared with trial users); other builders and the trial teams own other ranges.
MY_PORTS = range(17940, 17950)
_next = [0]


def my_port() -> int:
    """A port in our range that we can bind right now. Binding (not just a failed
    connect) proves it is free; circuitsd's own bind then fails loudly if something
    grabbed it in between. Ports are handed out in turn, so a test never reuses the
    port of the test just before it, whose cancelled server may still be closing (a
    client could otherwise reach that stale server and its old session)."""
    import socket
    n = len(MY_PORTS)
    for k in range(n):
        port = MY_PORTS[(_next[0] + k) % n]
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            _next[0] = (_next[0] + k + 1) % n
            return port
    raise RuntimeError(f"all of our ports {MY_PORTS.start}-{MY_PORTS.stop - 1} are in use")
