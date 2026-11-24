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
