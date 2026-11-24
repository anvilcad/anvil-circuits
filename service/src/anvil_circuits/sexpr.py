"""Reader for KiCad's s-expression files (.kicad_sch, .kicad_pcb, .kicad_sym).

We parse KiCad files ourselves instead of going through pcbnew because the
SWIG pcbnew API is deprecated upstream, there is no schematic API at all, and
the file format is stable and documented. A node is a list whose first item
is its tag: ``["at", 10.0, 20.0, 90.0]``. Quoted strings stay ``str``; bare
atoms that parse as numbers become ``float``; other bare atoms stay ``str``.
Quoted and bare strings are therefore not distinguished, which KiCad's own
grammar never needs.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any, Union

Node = list[Any]
Atom = Union[str, float]

_TOKEN = re.compile(r'\s*(?:(\()|(\))|"((?:[^"\\]|\\.)*)"|([^\s()"]+))', re.S)
_ESCAPES = {"n": "\n", "t": "\t", "\\": "\\", '"': '"', "r": "\r"}


class SexprError(ValueError):
    """Malformed s-expression input."""


def _unescape(s: str) -> str:
    if "\\" not in s:
        return s
    return re.sub(r"\\(.)", lambda m: _ESCAPES.get(m.group(1), m.group(1)), s)


def _atom(s: str) -> Atom:
    try:
        return float(s)
    except ValueError:
        return s


def parse(text: str) -> Node:
    """Parse one top-level s-expression and return it as nested lists."""
    stack: list[Node] = []
    root: Node | None = None
    pos = 0
    n = len(text)
    for m in _TOKEN.finditer(text):
        if m.start() != pos and text[pos : m.start()].strip():
            raise SexprError(f"unexpected text at offset {pos}")
        pos = m.end()
        open_, close, quoted, bare = m.groups()
        if open_:
            node: Node = []
            if stack:
                stack[-1].append(node)
            stack.append(node)
        elif close:
            if not stack:
                raise SexprError(f"unbalanced ')' at offset {m.start()}")
            done = stack.pop()
            if not stack:
                root = done
                break
        elif quoted is not None:
            if not stack:
                raise SexprError("atom outside any list")
            stack[-1].append(_unescape(quoted))
        else:
            if not stack:
                raise SexprError("atom outside any list")
            stack[-1].append(_atom(bare))
    if stack or root is None:
        raise SexprError(f"unterminated expression (read {pos} of {n} chars)")
    return root


def tag(node: Any) -> str | None:
    return node[0] if isinstance(node, list) and node and isinstance(node[0], str) else None


def children(node: Node, name: str) -> Iterator[Node]:
    """Direct children with the given tag."""
    for c in node[1:]:
        if isinstance(c, list) and c and c[0] == name:
            yield c


def child(node: Node, name: str) -> Node | None:
    return next(children(node, name), None)


def value(node: Node, name: str, default: Any = None) -> Any:
    """Second item of the first child named ``name``: ``(width 0.25)`` -> 0.25."""
    c = child(node, name)
    return c[1] if c is not None and len(c) > 1 else default


def prop(node: Node, key: str, default: str | None = None) -> str | None:
    """Value of ``(property "key" "value" ...)``."""
    for p in children(node, "property"):
        if len(p) > 2 and p[1] == key:
            return str(p[2])
    return default


def xy(node: Node | None) -> tuple[float, float]:
    if node is None:
        return (0.0, 0.0)
    return (float(node[1]), float(node[2]))


def at(node: Node) -> tuple[float, float, float]:
    """``(at x y [angle])`` of a node, with the angle defaulting to 0."""
    a = child(node, "at")
    if a is None:
        return (0.0, 0.0, 0.0)
    ang = float(a[3]) if len(a) > 3 and isinstance(a[3], float) else 0.0
    return (float(a[1]), float(a[2]), ang)
