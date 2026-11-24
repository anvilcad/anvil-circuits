"""circuitsd: the JSON-RPC 2.0 server (WebSocket, default ws://127.0.0.1:7880).

Same conventions as anvil's engine (anvil docs/CONTRACT.md sections 6 and 9):
errors carry ``data.kind``; notifications are pushed to every connection.
The service holds the state for electronics; clients (the anvil app, the
agent, the CLI) hold none.

Blocking work (KiCad calls, parsing a large board) runs in a worker thread
so one slow export never stalls frames or other clients.
"""

from __future__ import annotations

import asyncio
import json
import sys
import traceback
from collections.abc import Awaitable, Callable
from typing import Any

from websockets.asyncio.server import ServerConnection, serve

from . import __version__, kicad, spice
from .kicad_pcb import read_board
from .project import Project, ProjectError

PORT = 7880


class RpcError(Exception):
    def __init__(self, kind: str, message: str, data: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.data = data or {}


Handler = Callable[..., Awaitable[Any]]


class Service:
    def __init__(self) -> None:
        self.project: Project | None = None
        self.clients: dict[ServerConnection, str] = {}
        self.methods: dict[str, Handler] = {
            "circuits.hello": self.hello,
            "project.open": self.project_open,
            "project.get": self.project_get,
            "view.sheet": self.view_sheet,
            "view.board": self.view_board,
            "inspect": self.inspect,
            "check.erc": self.check_erc,
            "check.drc": self.check_drc,
            "spice.run": self.spice_run,
            "spice.result": self.spice_result,
        }
        self.runs: dict[str, dict[str, Any]] = {}
        self._run_seq = 0

    # -- plumbing ----------------------------------------------------------
    def need_project(self) -> Project:
        if self.project is None:
            raise RpcError("validation", "no project open; call project.open first")
        return self.project

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        msg = json.dumps({"jsonrpc": "2.0", "method": method, "params": params})
        for ws in list(self.clients):
            try:
                await ws.send(msg)
            except Exception:
                self.clients.pop(ws, None)

    async def handle(self, ws: ServerConnection, raw: str) -> str | None:
        try:
            req = json.loads(raw)
        except json.JSONDecodeError:
            return _error(None, -32700, "parse error", "validation")
        rid = req.get("id")
        fn = self.methods.get(req.get("method", ""))
        if fn is None:
            return _error(rid, -32601, f"unknown method {req.get('method')!r}", "not_supported")
        params = req.get("params") or {}
        try:
            result = await fn(ws=ws, **params) if fn == self.hello else await fn(**params)
        except RpcError as e:
            return _error(rid, -32000, str(e), e.kind, e.data)
        except (ProjectError, FileNotFoundError) as e:
            return _error(rid, -32000, str(e), "validation")
        except kicad.KiCadError as e:
            return _error(rid, -32000, str(e), "kicad")
        except spice.SpiceError as e:
            return _error(rid, -32000, str(e), "solver")
        except TypeError as e:  # wrong/missing params
            return _error(rid, -32602, str(e), "validation")
        except Exception as e:
            traceback.print_exc(file=sys.stderr)
            return _error(rid, -32603, f"{type(e).__name__}: {e}", "internal")
        return None if rid is None else json.dumps({"jsonrpc": "2.0", "id": rid, "result": result})

    async def connection(self, ws: ServerConnection) -> None:
        self.clients[ws] = "ui"
        try:
            async for raw in ws:
                reply = await self.handle(ws, raw if isinstance(raw, str) else raw.decode())
                if reply is not None:
                    await ws.send(reply)
        finally:
            self.clients.pop(ws, None)

    async def watch(self, interval: float = 0.5) -> None:
        while True:
            await asyncio.sleep(interval)
            if self.project is None:
                continue
            for ev in await asyncio.to_thread(self.project.changed):
                await self.notify("doc.changed", ev)

    # -- methods -----------------------------------------------------------
    async def hello(self, ws: ServerConnection, client: str = "ui") -> dict[str, Any]:
        self.clients[ws] = client
        return {"service": "anvil-circuits", "version": __version__, "contract": 0}

    async def project_open(self, path: str) -> dict[str, Any]:
        self.project = await asyncio.to_thread(Project.open_file, path)
        return self.project.info()

    async def project_get(self) -> dict[str, Any]:
        return self.need_project().info()

    async def view_sheet(self, sheet: str | None = None, svg: bool = True,
                         nets: bool = True) -> dict[str, Any]:
        p = self.need_project()
        sheet = sheet or p.schematic.name
        hit = await asyncio.to_thread(p.sheet_hitmap, sheet, nets)
        out: dict[str, Any] = {"sheet": sheet, "hitmap": hit}
        if svg:
            out["svg"] = await asyncio.to_thread(p.sheet_svg, sheet)
        return out

    async def view_board(self, layers: list[str] | None = None,
                         svg: bool = True) -> dict[str, Any]:
        p = self.need_project()
        layers = layers or ["F.Cu", "B.Cu", "F.Silkscreen", "Edge.Cuts"]
        out: dict[str, Any] = {"layers": layers,
                               "hitmap": await asyncio.to_thread(p.board_hitmap)}
        if svg:
            out["svg"] = await asyncio.to_thread(p.board_svg, layers)
        return out

    async def inspect(self, id: str) -> dict[str, Any]:  # noqa: A002 - contract name
        p = self.need_project()
        nl = await asyncio.to_thread(p.netlist)
        if id not in nl.components:
            raise RpcError("validation", f"no component {id!r}")
        pins = {pin: net for (ref, pin), net in nl.pin_nets.items() if ref == id}
        out: dict[str, Any] = {"id": id, **nl.components[id], "pins": pins}
        for f in await asyncio.to_thread(p.sheet_files):
            from .kicad_sch import read_sheet
            for s in (await asyncio.to_thread(read_sheet, f)).symbols:
                if id in s["instances"]:
                    out["sim"] = s["sim"]
                    out["sheet_file"] = str(f.relative_to(p.root))
        if p.board.exists():
            b = await asyncio.to_thread(read_board, p.board)
            fp = next((x for x in b.footprints if x["id"] == id), None)
            if fp:
                out["board"] = {k: fp[k] for k in ("xy", "angle", "side", "bbox", "footprint")}
        return out

    async def _check(self, kind: str) -> dict[str, Any]:
        p = self.need_project()
        import tempfile
        from pathlib import Path
        src = p.schematic if kind == "erc" else p.board
        sub = "sch" if kind == "erc" else "pcb"
        with tempfile.TemporaryDirectory(prefix="ac-chk-") as d:
            out = Path(d) / "report.json"
            # kicad-cli exits non-zero when violations exist only with --exit-code-violations
            await asyncio.to_thread(kicad.run, [sub, kind, "--format", "json", "--units", "mm",
                                                "-o", str(out), str(src)])
            report = json.loads(out.read_text())
        return {"kind": kind, "violations": _flatten_violations(report),
                "kicad_version": report.get("kicad_version")}

    async def spice_run(self, analysis: dict[str, Any], window_s: list[float] | None = None,
                        netlist: str | None = None) -> dict[str, Any]:
        """Start a simulation of the open project's schematic (or of a given netlist).

        Replies at once with a run id; `spice.done {run_id, status}` follows and
        `spice.result {run_id}` returns vectors (KiCad net names) and power.
        """
        line = analysis_line(analysis)
        self._run_seq += 1
        rid = f"spice-{self._run_seq:04d}"
        p = None if netlist is not None else self.need_project()
        self.runs[rid] = {"status": "running", "analysis": analysis}

        async def work() -> None:
            try:
                text = netlist if netlist is not None else await asyncio.to_thread(p.spice_netlist)
                prep = spice.prepare(text, [line])
                plots, log = await asyncio.to_thread(spice.run, prep, 600,
                                                     p.root if p else None)
                last = plots[-1]
                res: dict[str, Any] = {"status": "ok", "analysis": analysis, "plot": last.name,
                                       "vectors": spice.vectors_for_kicad(last, prep)}
                if not last.complex:
                    w = window_s or [None, None]
                    res["power"] = spice.summarise(last, prep, w[0], w[1])
                    if res["power"]["balance"]["ok"] is False:
                        res["status"] = "failed_checks"
                self.runs[rid] = res
            except Exception as e:  # reported through the result, never lost
                self.runs[rid] = {"status": "error", "analysis": analysis,
                                  "error": {"kind": "solver" if isinstance(e, spice.SpiceError)
                                            else "kicad" if isinstance(e, kicad.KiCadError)
                                            else "internal", "message": str(e)}}
            await self.notify("spice.done", {"run_id": rid, "status": self.runs[rid]["status"]})

        asyncio.create_task(work())
        return {"run_id": rid, "started": True}

    async def spice_result(self, run_id: str) -> dict[str, Any]:
        if run_id not in self.runs:
            raise RpcError("validation", f"no run {run_id!r}")
        return {"run_id": run_id, **self.runs[run_id]}

    async def check_erc(self) -> dict[str, Any]:
        return await self._check("erc")

    async def check_drc(self) -> dict[str, Any]:
        return await self._check("drc")


_ANALYSIS = {
    "op": lambda a: ".op",
    "tran": lambda a: f".tran {a['step']} {a['stop']}" + (f" {a['start']}" if 'start' in a else ""),
    "ac": lambda a: f".ac {a.get('sweep', 'dec')} {a.get('points', 20)} {a['fstart']} {a['fstop']}",
    "dc": lambda a: f".dc {a['source']} {a['start']} {a['stop']} {a['step']}",
}


def analysis_line(a: dict[str, Any]) -> str:
    """{"kind": "tran", "step": "1u", "stop": "10m"} -> ".tran 1u 10m"."""
    kind = a.get("kind")
    if kind not in _ANALYSIS:
        raise RpcError("validation", f"analysis kind must be one of {sorted(_ANALYSIS)}")
    try:
        return _ANALYSIS[kind](a)
    except KeyError as e:
        raise RpcError("validation", f"{kind} analysis needs {e}") from None


def _flatten_violations(report: dict[str, Any]) -> list[dict[str, Any]]:
    """KiCad's ERC JSON nests violations per sheet; DRC has several lists. Flatten both."""
    out: list[dict[str, Any]] = []
    groups: list[tuple[str | None, list[Any]]] = []
    for sh in report.get("sheets", []):
        groups.append((sh.get("path"), sh.get("violations", [])))
    for key in ("violations", "unconnected_items", "schematic_parity"):
        if key in report:
            groups.append((None, report[key]))
    for sheet, vs in groups:
        for i, v in enumerate(vs):
            items = v.get("items", [])
            out.append({
                "id": f"{v.get('type')}#{len(out)}",
                "type": v.get("type"),
                "severity": v.get("severity"),
                "msg": v.get("description"),
                "sheet": sheet,
                "xy": [items[0]["pos"]["x"], items[0]["pos"]["y"]] if items and "pos" in items[0]
                      else None,
                "items": [{"msg": it.get("description"), "uuid": it.get("uuid"),
                           "xy": [it["pos"]["x"], it["pos"]["y"]] if "pos" in it else None}
                          for it in items],
            })
    return out


def _error(rid: Any, code: int, message: str, kind: str,
           data: dict[str, Any] | None = None) -> str:
    return json.dumps({"jsonrpc": "2.0", "id": rid,
                       "error": {"code": code, "message": message,
                                 "data": {"kind": kind, **(data or {})}}})


async def run(host: str = "127.0.0.1", port: int = PORT, project: str | None = None) -> None:
    svc = Service()
    if project:
        await svc.project_open(project)
    async with serve(svc.connection, host, port, max_size=64 * 2**20):
        print(f"anvil-circuits: listening on ws://{host}:{port}", file=sys.stderr, flush=True)
        await svc.watch()
