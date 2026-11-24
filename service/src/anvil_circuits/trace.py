"""Line trace and global-variable watch for AVR firmware (CR-motion-3, item 4).

The runtime samples the program counter every N cycles (about 1 % slower at N = 64,
measured) and reads globals by address. This module turns those into what a user
reads: sketch file and line with hit counts, and variable values, using the
toolchain's own avr-addr2line and avr-nm on the build's ELF (cached per build).
Locals are out of reach: they need DWARF location decoding per program counter.
"""

from __future__ import annotations

import glob
import struct
import subprocess
from pathlib import Path
from typing import Any

from .paths import home

_tools: dict[str, str] = {}
_lines: dict[tuple[str, float], dict[int, str]] = {}   # (elf, mtime) -> byte addr -> "file:line"
_syms: dict[tuple[str, float], dict[str, tuple[int, int]]] = {}
_FMT = {"i8": "<b", "u8": "<B", "i16": "<h", "u16": "<H", "i32": "<i", "u32": "<I", "f32": "<f"}
_DEFAULT = {1: "u8", 2: "i16", 4: "i32"}


class TraceError(ValueError):
    pass


def _tool(name: str) -> str:
    if name not in _tools:
        hits = glob.glob(str(home() / "arduino" / "data" / "packages" / "arduino" / "tools" /
                             "avr-gcc" / "*" / "bin" / name))
        if not hits:
            raise TraceError(f"{name} not found (installed with the Arduino AVR core)")
        _tools[name] = sorted(hits)[-1]
    return _tools[name]


def symbols(elf: Path) -> dict[str, tuple[int, int]]:
    """Global data symbols: name -> (data-space address, size in bytes)."""
    key = (str(elf), elf.stat().st_mtime)
    if key not in _syms:
        out = subprocess.run([_tool("avr-nm"), "-S", "-C", str(elf)], capture_output=True,
                             text=True, check=True).stdout
        syms: dict[str, tuple[int, int]] = {}
        for line in out.splitlines():
            f = line.split(maxsplit=3)
            if len(f) == 4 and f[2] in "bBdD":
                addr = int(f[0], 16)
                if addr >= 0x800000:  # data space; AVR RAM is mapped at 0x800000 in the ELF
                    syms[f[3]] = (addr - 0x800000, int(f[1], 16))
        _syms[key] = syms
    return _syms[key]


def resolve_watch(elf: Path, watch: list[str]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """["counter", "setpoint:f32"] -> runtime watch list, plus name -> type."""
    syms = symbols(elf)
    out, types = [], {}
    for w in watch:
        name, _, typ = w.partition(":")
        if name not in syms:
            raise TraceError(f"no global {name!r} in the firmware (locals are not watchable)")
        addr, size = syms[name]
        typ = typ or _DEFAULT.get(size, "raw")
        if typ != "raw" and struct.calcsize(_FMT[typ]) > size:
            raise TraceError(f"{name} is {size} bytes, too small for {typ}")
        out.append({"name": name, "addr": addr, "size": size})
        types[name] = typ
    return out, types


def decode_vars(raw: dict[str, list[int]], types: dict[str, str]) -> dict[str, Any]:
    vals: dict[str, Any] = {}
    for name, b in raw.items():
        t = types.get(name, "raw")
        if t == "raw":
            vals[name] = bytes(b).hex()
        else:
            v = struct.unpack(_FMT[t], bytes(b[:struct.calcsize(_FMT[t])]))[0]
            vals[name] = round(v, 6) if t == "f32" else v
    return vals


def lines(elf: Path, pc_hits: dict[str, int], sketch_dir: Path) -> list[dict[str, Any]]:
    """{pc (word address): hits} -> [{file, line, hits}] for the sketch, rest as "library"."""
    key = (str(elf), elf.stat().st_mtime)
    cache = _lines.setdefault(key, {})
    want = sorted({int(pc) * 2 for pc in pc_hits} - set(cache))
    if want:
        out = subprocess.run([_tool("avr-addr2line"), "-e", str(elf)] + [hex(a) for a in want],
                             capture_output=True, text=True, check=True).stdout.splitlines()
        cache.update(zip(want, out))
    agg: dict[tuple[str, int], int] = {}
    lib = 0
    sk = str(sketch_dir.resolve())
    for pc, n in pc_hits.items():
        loc = cache.get(int(pc) * 2, "??:0")
        f, _, ln = loc.rpartition(":")
        ln = ln.split()[0] if ln else "0"
        if f.startswith(sk) and ln.isdigit():
            k = (str(Path(f).relative_to(sk)), int(ln))
            agg[k] = agg.get(k, 0) + n
        else:
            lib += n
    res = [{"file": f, "line": ln, "hits": n} for (f, ln), n in sorted(agg.items(), key=lambda kv: -kv[1])]
    if lib:
        res.append({"file": "library", "line": None, "hits": lib})
    return res
