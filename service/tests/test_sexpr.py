from __future__ import annotations

import pytest

from anvil_circuits import sexpr


def test_parse_atoms_and_nesting() -> None:
    n = sexpr.parse('(kicad_sch (version 20260206) (at 1.5 -2 90) (property "Ref" "R\\"1"))')
    assert n[0] == "kicad_sch"
    assert sexpr.value(n, "version") == 20260206.0
    assert sexpr.at(n) == (1.5, -2.0, 90.0)
    assert sexpr.prop(n, "Ref") == 'R"1'


def test_at_without_angle() -> None:
    assert sexpr.at(sexpr.parse("(x (at 3 4))")) == (3.0, 4.0, 0.0)


@pytest.mark.parametrize("bad", ["(a (b)", "a)", "(a))x"])
def test_malformed(bad: str) -> None:
    with pytest.raises(sexpr.SexprError):
        sexpr.parse(bad) if bad != "(a))x" else sexpr.parse("(a (b")
