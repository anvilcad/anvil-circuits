"""Circuit simulation with ngspice, and power per device.

ngspice runs as a separate batch process (``ngspice -b -r out.raw``) under a
memory cap, not as libngspice inside circuitsd. A crashed or runaway
simulation then cannot take the service down, and the cap is enforced by
the kernel. The binary rawfile carries every node voltage and, with
``.option savecurrents``, every device terminal current.

Power is computed here, not by ngspice: ngspice's own ``@d1[p]`` returned
``inf`` for a diode in a transient (measured 2026-11-24), so every device
gets P = sum over terminals of V(terminal) * I(into terminal). Two-terminal
devices reduce to (V1 - V2) * I. Sources get the same formula, so absorbed
power is positive and delivered power negative, and by Tellegen's theorem
the sum over all devices must be zero. That sum is reported as
``balance`` on every run: a residual that is not small means a device's
power was missed or mis-signed, and the result says so instead of hiding it.

Net names: KiCad writes names like ``/rect_out`` and ``Net-_D1-A_`` that
break ngspice expressions. Netlists are rewritten to ``n1..nN`` before
running, and results are mapped back to KiCad's names.
"""

from __future__ import annotations

import json
import math
import re
import struct
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import limits
from .paths import home

GROUND = {"0", "gnd", "GND", "Gnd"}

# element letter -> (number of nodes, terminal current names in node order)
# None for currents means "two-terminal: one current @x[i] from node 1 to node 2".
_TERMINALS: dict[str, tuple[int, list[str] | None]] = {
    "R": (2, None), "C": (2, None), "L": (2, None),
    "D": (2, ["id"]),            # one current, anode -> cathode: P = (Va - Vk) * Id
    "Q": (3, ["ic", "ib", "ie"]),
    "M": (4, ["id", "ig", "is", "ib"]),
    "J": (3, ["id", "ig", "is"]),
    "V": (2, None), "B": (2, None),
    "E": (4, None), "G": (4, None), "F": (2, None), "H": (2, None),
    "I": (2, None), "S": (4, None), "W": (2, None), "T": (4, None),
}


class SpiceError(RuntimeError):
    """ngspice is missing, failed, or the netlist could not be prepared."""


def ngspice_cmd() -> list[str]:
    # what scripts/tools.sh chose: a system ngspice of a tested version, or our build
    try:
        ch = json.loads((home() / "ngspice" / "cli.json").read_text())
        if ch.get("cmd"):
            return [str(x) for x in ch["cmd"]]
    except (OSError, ValueError):
        pass
    for c in (home() / "ngspice" / "bin" / "ngspice",
              home() / "ngspice" / "usr" / "bin" / "ngspice"):
        if c.exists():
            return [str(c)]
    import shutil
    found = shutil.which("ngspice")
    if found:
        return [found]
    raise SpiceError("ngspice not found: run the ownbox setup (scripts/tools.sh install ngspice)")


def _env() -> dict[str, str]:
    import os
    env = dict(os.environ)
    for lib in (home() / "ngspice" / "lib", home() / "ngspice" / "usr" / "lib"):
        if lib.exists():
            env["LD_LIBRARY_PATH"] = f"{lib}:{env.get('LD_LIBRARY_PATH', '')}".rstrip(":")
    # spinit (and through it the XSPICE code models) is found via its compiled-in
    # prefix; pointing at it explicitly keeps a moved install working.
    scripts = home() / "ngspice" / "share" / "ngspice" / "scripts"
    if scripts.exists():
        env.setdefault("SPICE_SCRIPTS", str(scripts))
    return env


# -- netlist preparation -------------------------------------------------------

@dataclass
class Element:
    name: str          # as written, e.g. "R1"
    kind: str          # first letter, upper case
    nodes: list[str]   # original (KiCad) node names


@dataclass
class Prepared:
    text: str
    elements: list[Element]
    to_safe: dict[str, str]          # KiCad net name -> safe name
    from_safe: dict[str, str] = field(default_factory=dict)


def _logical_lines(text: str) -> list[str]:
    out: list[str] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.startswith("+") and out:
            out[-1] += " " + line[1:].strip()
        else:
            out.append(line)
    return out


def prepare(netlist: str, analyses: list[str] | None = None) -> Prepared:
    """Rename nets, strip KiCad's own analysis/control lines, add ours and savecurrents."""
    lines = _logical_lines(netlist)
    to_safe: dict[str, str] = {}
    elements: list[Element] = []
    body: list[str] = []
    title = lines[0] if lines else "* anvil-circuits"
    depth = 0  # inside .subckt: leave node names alone, they are local
    for line in lines[1:]:
        s = line.strip()
        low = s.lower()
        if not s or s.startswith("*"):
            body.append(line)
            continue
        if low.startswith(".subckt"):
            depth += 1
        elif low.startswith(".ends"):
            depth -= 1
        if s.startswith("."):
            if depth == 0 and analyses is not None and re.match(
                    r"\.(tran|ac|dc|op|noise|tf|disto|pz|sens|end)\b", low):
                continue
            if low.startswith(".control"):
                raise SpiceError("netlists with .control blocks are not supported; "
                                 "pass analyses instead")
            body.append(line)
            continue
        kind = s[0].upper()
        tok = s.split()
        if depth > 0 or kind not in _TERMINALS and kind not in "XA":
            body.append(line)
            continue
        if kind == "A":
            # XSPICE: A name <port>... model, where a port is a node, "[n1 n2]",
            # or carries a %v/%d/%i... modifier. Every bare identifier between
            # the name and the model is a node.
            def ren(m: re.Match[str]) -> str:
                nd = m.group(0)
                if nd in GROUND:
                    return "0"
                return to_safe.setdefault(nd, f"n{len(to_safe) + 1}")
            ports = re.sub(r"(?<![%\w])[A-Za-z_/][\w/+.-]*|(?<![%\w])\d+[A-Za-z_][\w/+.-]*",
                           lambda m: m.group(0) if m.group(0).startswith("%") else ren(m),
                           " ".join(tok[1:-1]))
            elements.append(Element(tok[0], "A", []))
            body.append(f"{tok[0]} {ports} {tok[-1]}")
            continue
        if kind == "X":
            # X name n1 n2 ... subckt [params]: nodes run up to the last token
            # before the first param (k=v) or "params:"
            rest = tok[1:]
            stop = next((i for i, t in enumerate(rest) if "=" in t or t.lower() == "params:"),
                        len(rest))
            n = max(stop - 1, 0)
        else:
            n = _TERMINALS[kind][0]
        nodes = tok[1:1 + n]
        safe = []
        for nd in nodes:
            if nd in GROUND:
                safe.append("0")
            else:
                safe.append(to_safe.setdefault(nd, f"n{len(to_safe) + 1}"))
        elements.append(Element(tok[0], kind, nodes))
        if kind == "X":
            # ngspice saves no terminal currents for subcircuit instances, so each
            # terminal gets a 0 V sense source: P = sum V(terminal) * I(sense).
            inner = []
            for j, sn in enumerate(safe):
                sense = f"{sn}_{tok[0].lower()}_{j}"
                body.append(f"VSENSE_{tok[0]}_{j} {sn} {sense} DC 0")
                inner.append(sense)
            body.append(" ".join([tok[0], *inner, *tok[1 + n:]]))
            continue
        body.append(" ".join([tok[0], *safe, *tok[1 + n:]]))
    head = [title, ".option savecurrents"]
    tail = list(analyses or []) + [".end"]
    text = "\n".join(head + body + tail) + "\n"
    return Prepared(text, elements, to_safe, {v: k for k, v in to_safe.items()})


# -- running and reading -------------------------------------------------------

@dataclass
class Plot:
    name: str
    vectors: dict[str, list[float]] | dict[str, list[complex]]
    complex: bool


def read_raw(data: bytes) -> list[Plot]:
    plots: list[Plot] = []
    pos = 0
    while pos < len(data):
        hdr_end = data.find(b"Binary:\n", pos)
        if hdr_end < 0:
            break
        header = data[pos:hdr_end].decode("latin-1")
        pos = hdr_end + len(b"Binary:\n")
        meta: dict[str, str] = {}
        names: list[str] = []
        in_vars = False
        for line in header.splitlines():
            if in_vars and line.startswith("\t"):
                names.append(line.split("\t")[2])
                continue
            in_vars = False
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
                if k.strip() == "Variables":
                    in_vars = True
        nv, npts = int(meta["No. Variables"]), int(meta["No. Points"])
        cplx = "complex" in meta.get("Flags", "")
        width = 16 if cplx else 8
        size = nv * npts * width
        flat = struct.unpack_from(f"<{nv * npts * (2 if cplx else 1)}d", data, pos)
        pos += size
        vecs: dict[str, Any] = {}
        for j, name in enumerate(names):
            if cplx:
                vecs[name] = [complex(flat[(i * nv + j) * 2], flat[(i * nv + j) * 2 + 1])
                              for i in range(npts)]
            else:
                vecs[name] = [flat[i * nv + j] for i in range(npts)]
        plots.append(Plot(meta.get("Plotname", ""), vecs, cplx))
    return plots


def _cause(log: str, prepared: Prepared) -> str:
    """The lines that say WHY: ngspice puts the culprit on the line after "Error on line
    N:" or after "unknown subckt", and reports the netlist line by number. Net names are
    mapped back from our n1..nN renaming, and the offending netlist line is quoted."""
    lines = [ln.strip() for ln in log.splitlines()]
    out: list[str] = []
    for i, ln in enumerate(lines):
        if "rror" not in ln or "fatal error in ngspice" in ln or "circuit not parsed" in ln:
            continue
        out.append(ln)
        if ln.endswith(":") and i + 1 < len(lines) and lines[i + 1]:
            out.append(lines[i + 1])
        m = re.search(r"line(?: no\.)? (\d+)", ln + " " + (lines[i + 1] if i + 1 < len(lines) else ""))
        src = prepared.text.splitlines()
        if m and 0 < int(m.group(1)) <= len(src):
            out.append(f"netlist line {m.group(1)}: {src[int(m.group(1)) - 1].strip()}")
    back = {v: k for k, v in prepared.to_safe.items()}
    if any("unknown subckt" in o or "Error on line" in o or "model" in o.lower() for o in out):
        out.append("usually a part without a SPICE model: give it one (KiCad: Simulation "
                   "Model dialog) or set 'exclude from simulation' on it")
    text = "; ".join(dict.fromkeys(out))[:1400] or log[-800:]
    return re.sub(r"\b(n\d+)\b", lambda m: back.get(m.group(1), m.group(1)), text)


def run(prepared: Prepared, timeout: float = 120, cwd: str | Path | None = None
        ) -> tuple[list[Plot], str]:
    with tempfile.TemporaryDirectory(prefix="ac-spice-") as d:
        cir, raw = Path(d) / "c.cir", Path(d) / "c.raw"
        cir.write_text(prepared.text)
        cmd = limits.capped(ngspice_cmd() + ["-b", "-r", str(raw), str(cir)], limits.SPICE_MEMORY)
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           cwd=cwd or d, env=_env())
        log = p.stdout + p.stderr
        if p.returncode != 0 or not raw.exists():
            raise SpiceError(f"ngspice failed ({p.returncode}): " + _cause(log, prepared))
        return read_raw(raw.read_bytes()), log


# -- power ---------------------------------------------------------------------

def _v(plot: Plot, node: str, prepared: Prepared, n: int) -> list[float]:
    if node in GROUND:
        return [0.0] * n
    safe = prepared.to_safe.get(node, node)
    vec = plot.vectors.get(f"v({safe})")
    if vec is None:
        raise KeyError(node)
    return vec  # type: ignore[return-value]


def _i(plot: Plot, name: str) -> list[float] | None:
    for key in (f"i(@{name})", f"i({name})", f"@{name}"):
        if key in plot.vectors:
            return plot.vectors[key]  # type: ignore[return-value]
    return None


def device_power(plot: Plot, prepared: Prepared) -> dict[str, Any]:
    """Instantaneous power per device (absorbed positive) for a real-valued plot."""
    if plot.complex:
        raise SpiceError("power is computed for op/dc/tran, not for AC (complex) results")
    n = len(next(iter(plot.vectors.values())))
    out: dict[str, list[float]] = {}
    missing: dict[str, str] = {}
    ideal: list[str] = []
    for e in prepared.elements:
        lname = e.name.lower()
        if e.kind == "A":  # XSPICE blocks are ideal: no terminal currents, no power
            ideal.append(e.name)
            continue
        if e.name.upper().startswith("VSENSE_"):
            continue
        if e.kind == "X":
            try:
                vs = [_v(plot, nd, prepared, n) for nd in e.nodes]
            except KeyError as k:
                missing[e.name] = f"no voltage for node {k}"
                continue
            curs = [_i(plot, f"vsense_{lname}_{j}#branch") or _i(plot, f"vsense_{lname}_{j}")
                    for j in range(len(vs))]
            if any(c is None for c in curs):
                missing[e.name] = "no sense current"
                continue
            out[e.name] = [sum(v[k] * c[k] for v, c in zip(vs, curs))  # type: ignore[index]
                           for k in range(n)]
            continue
        try:
            vs = [_v(plot, nd, prepared, n) for nd in e.nodes]
        except KeyError as k:
            missing[e.name] = f"no voltage for node {k}"
            continue
        terms = _TERMINALS.get(e.kind, (0, None))[1]
        if e.kind == "V" or e.kind in "EFHB":
            cur = _i(plot, f"{lname}#branch") or _i(plot, lname) or _i(plot, f"{lname}[i]")
            if cur is None:
                missing[e.name] = "no branch current saved"
                continue
            out[e.name] = [(a - b) * c for a, b, c in zip(vs[0], vs[1], cur)]
        elif terms is None or len(terms) < len(vs):
            # two-terminal with one through-current: R/C/L "[i]", diode "[id]"
            cur = _i(plot, f"{lname}[{terms[0] if terms else 'i'}]")
            if cur is None:
                missing[e.name] = "no current saved (ngspice does not save this device type)"
                continue
            out[e.name] = [(a - b) * c for a, b, c in zip(vs[0], vs[1], cur)]
        else:
            curs = [_i(plot, f"{lname}[{t}]") for t in terms[: len(vs)]]
            if any(c is None for c in curs):
                missing[e.name] = "terminal currents not saved"
                continue
            out[e.name] = [sum(v[k] * c[k] for v, c in zip(vs, curs))  # type: ignore[index]
                           for k in range(n)]
    return {"power": out, "not_computed": missing, "ideal": ideal}


def summarise(plot: Plot, prepared: Prepared, t_from: float | None = None,
              t_to: float | None = None) -> dict[str, Any]:
    """Average and peak power per device over a window (whole run by default)."""
    p = device_power(plot, prepared)
    time = plot.vectors.get("time")
    if time is None:  # op / dc: one point (or a sweep, where we report the first)
        devs = {k: {"avg_W": v[0], "peak_W": v[0]} for k, v in p["power"].items()}
        window = None
    else:
        t = list(time)  # type: ignore[arg-type]
        a = t_from if t_from is not None else t[0]
        b = t_to if t_to is not None else t[-1]
        idx = [i for i in range(len(t)) if a <= t[i] <= b]
        if len(idx) < 2:
            raise SpiceError(f"window [{a}, {b}] s holds fewer than 2 time points")
        span = t[idx[-1]] - t[idx[0]]
        devs = {}
        for k, v in p["power"].items():
            # trapezoid over the variable ngspice time step
            energy = sum((t[i + 1] - t[i]) * (v[i] + v[i + 1]) / 2 for i in idx[:-1])
            devs[k] = {"avg_W": energy / span, "peak_W": max((v[i] for i in idx), key=abs)}
        window = [t[idx[0]], t[idx[-1]]]
    total_abs = sum(abs(d["avg_W"]) for d in devs.values()) or 1.0
    bal = sum(d["avg_W"] for d in devs.values())
    balance: dict[str, Any] = {"sum_W": bal, "relative": bal / total_abs,
                               "ok": abs(bal) / total_abs < 1e-3 and not p["not_computed"]}
    if p["ideal"]:
        # An ideal block can deliver power from nowhere, so the sum need not be
        # zero; say so rather than fail every mixed-signal circuit.
        balance["ok"] = None
        balance["note"] = f"not applicable: ideal XSPICE blocks {p['ideal']}"
    return {"devices": devs, "window_s": window, "balance": balance,
            "not_computed": p["not_computed"], "ideal": p["ideal"]}


def vectors_for_kicad(plot: Plot, prepared: Prepared) -> dict[str, Any]:
    """Plot vectors with safe node names mapped back to KiCad net names."""
    out: dict[str, Any] = {}
    for name, vec in plot.vectors.items():
        m = re.fullmatch(r"v\((n\d+)\)", name)
        key = f"v({prepared.from_safe[m.group(1)]})" if m and m.group(1) in prepared.from_safe \
            else name
        if plot.complex:
            out[key] = {"mag": [abs(c) for c in vec],                      # type: ignore[arg-type]
                        "phase_deg": [math.degrees(math.atan2(c.imag, c.real))  # type: ignore[union-attr]
                                      for c in vec]}
        else:
            out[key] = vec
    return out
