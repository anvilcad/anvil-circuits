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
import contextvars
import json
import re
import sys
import traceback
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

import os

from . import __version__, anvil_link, firmware, kicad, power, spice
from .runtime import Run, RuntimeError_
from .wiring import BOARDS as WIRING_BOARDS
from .wiring import PART_TYPES as WIRING_PART_TYPES
from .wiring import Wiring, WiringError
from .kicad_pcb import read_board
from .project import Project, ProjectError

PORT = 7880


CONTRACT_REVISION = "r53"  # section 40, links to external services (CR-circuits-1)
CONTRACT_SECTIONS = [40]


class RpcError(Exception):
    def __init__(self, kind: str, message: str, data: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.data = data or {}


Handler = Callable[..., Awaitable[Any]]


class Session:
    """One client connection's view: which project it has open, its running
    simulation and the duties of its last run.

    Several clients share one circuitsd (the app, the ask agent, the CLI), so
    none of this may be global: the agent opening its own copy of a project, or
    running sim.script, must not switch or stop what the user's app is showing.
    Sessions on the same project share the Project (one file watcher) and its
    wiring documents (they are files; undo must see every edit).
    """

    def __init__(self, ws: ServerConnection | None, root: Path | None = None) -> None:
        self.ws = ws
        self.client = "ui"
        self.root = root
        self.sim: Run | None = None
        self.last_stats: dict[str, Any] | None = None


class Service:
    def __init__(self) -> None:
        self.projects: dict[Path, Project] = {}
        self.wirings_by_root: dict[Path, dict[str, Wiring]] = {}
        self.sessions: dict[ServerConnection, Session] = {}
        self.default = Session(None)  # CLI use and `serve --project`
        self._cur: contextvars.ContextVar[Session] = contextvars.ContextVar("session",
                                                                           default=self.default)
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
            "wiring.list": self.wiring_list,
            "wiring.get": self.wiring_get,
            "wiring.op": self.wiring_op,
            "wiring.undo": self.wiring_undo,
            "wiring.redo": self.wiring_redo,
            "fw.list": self.fw_list,
            "fw.read": self.fw_read,
            "fw.write": self.fw_write,
            "fw.build": self.fw_build,
            "sim.start": self.sim_start,
            "sim.pause": self.sim_pause,
            "sim.resume": self.sim_resume,
            "sim.reset": self.sim_reset,
            "sim.step": self.sim_step,
            "sim.stop": self.sim_stop,
            "sim.input": self.sim_input,
            "sim.serial_write": self.sim_serial_write,
            "sim.pins": self.sim_pins,
            "sim.expect": self.sim_expect,
            "sim.script": self.sim_script,
            "sim.inputs": self.sim_inputs,
            "sim.stats": self.sim_stats,
            "power.table": self.power_table,
            "link.plan": self.link_plan,
            "link.push": self.link_push,
            "link.study_template": self.link_study_template,
            "link.temperatures": self.link_temperatures,
        }

        self.runs: dict[str, dict[str, Any]] = {}
        self._run_seq = 0

    # -- sessions ----------------------------------------------------------
    @property
    def session(self) -> Session:
        return self._cur.get()

    @property
    def project(self) -> Project | None:
        r = self.session.root
        return self.projects.get(r) if r else None

    @project.setter
    def project(self, p: Project) -> None:  # used by the CLI
        self.projects[p.root] = p
        self.session.root = p.root

    @property
    def wirings(self) -> dict[str, Wiring]:
        return self.wirings_by_root.setdefault(self.need_project().root, {})

    @property
    def sim(self) -> Run | None:
        return self.session.sim

    @sim.setter
    def sim(self, run: Run | None) -> None:
        self.session.sim = run

    @property
    def last_stats(self) -> dict[str, Any] | None:
        return self.session.last_stats

    @last_stats.setter
    def last_stats(self, v: dict[str, Any] | None) -> None:
        self.session.last_stats = v

    # -- plumbing ----------------------------------------------------------
    def need_project(self) -> Project:
        if self.project is None:
            raise RpcError("validation", "no project open; call project.open first")
        return self.project

    async def _send(self, sess: Session, msg: str) -> None:
        if sess.ws is None:
            return
        try:
            await sess.ws.send(msg)
        except Exception:
            self.sessions.pop(sess.ws, None)

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        """To the session this work belongs to (the context carries it into tasks)."""
        await self._send(self.session, json.dumps({"jsonrpc": "2.0", "method": method,
                                                   "params": params}))

    async def notify_project(self, root: Path, method: str, params: dict[str, Any]) -> None:
        """To every session that has this project open (file changes, wiring edits)."""
        msg = json.dumps({"jsonrpc": "2.0", "method": method, "params": params})
        for sess in list(self.sessions.values()):
            if sess.root == root:
                await self._send(sess, msg)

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
        except (WiringError, firmware.FirmwareError) as e:
            return _error(rid, -32000, str(e), "validation")
        except RuntimeError_ as e:
            return _error(rid, -32000, str(e), "runtime")
        except anvil_link.LinkError as e:
            return _error(rid, -32000, str(e), "engine")
        except TypeError as e:  # wrong/missing params
            return _error(rid, -32602, str(e), "validation")
        except Exception as e:
            traceback.print_exc(file=sys.stderr)
            return _error(rid, -32603, f"{type(e).__name__}: {e}", "internal")
        return None if rid is None else json.dumps({"jsonrpc": "2.0", "id": rid, "result": result})

    async def connection(self, ws: ServerConnection) -> None:
        sess = Session(ws, self.default.root)  # starts on the project `serve --project` opened
        self.sessions[ws] = sess
        self._cur.set(sess)  # this handler's task (and tasks it creates) see this session
        try:
            async for raw in ws:
                reply = await self.handle(ws, raw if isinstance(raw, str) else raw.decode())
                if reply is not None:
                    await ws.send(reply)
        except ConnectionClosed:
            pass  # a client that drops its socket without a close frame is normal, not an error
        finally:
            self.sessions.pop(ws, None)
            if sess.sim is not None:  # a client that goes away takes its simulation with it
                await sess.sim.stop()

    async def watch(self, interval: float = 0.5) -> None:
        while True:
            await asyncio.sleep(interval)
            open_roots = {s.root for s in self.sessions.values()} | {self.default.root}
            for root, proj in list(self.projects.items()):
                if root not in open_roots:
                    del self.projects[root]  # nobody has it open any more
                    self.wirings_by_root.pop(root, None)
                    continue
                for ev in await asyncio.to_thread(proj.changed):
                    await self.notify_project(root, "doc.changed", ev)
                    if ev.get("kind") == "kicad_pcb":
                        await self._mark_links_stale(proj, ev)

    # -- methods -----------------------------------------------------------
    async def hello(self, ws: ServerConnection, client: str = "ui") -> dict[str, Any]:
        self.session.client = client
        # The anvil contract revision this service implements, same form as the engine's
        # hello ("r53"), and the sections it covers, so a client (anvil help, Ask) can tell
        # "agreed" from "shipped". Bump with the CONTRACT.md entry when we ship a change.
        return {"service": "anvil-circuits", "version": __version__,
                "contract": CONTRACT_REVISION, "sections": CONTRACT_SECTIONS}

    async def project_open(self, path: str) -> dict[str, Any]:
        proj = await asyncio.to_thread(Project.open_file, path)
        if proj.root in self.projects:  # already open in another session: share it
            proj = self.projects[proj.root]
        self.projects[proj.root] = proj
        if self.sim is not None and self.session.root != proj.root:
            await self.sim.stop()  # a run belongs to the project it was started on
            self.sim = None
        self.session.root = proj.root
        return proj.info()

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

    # -- wiring (Run stage) -------------------------------------------------
    def _wiring(self, name: str | None, must_exist: bool = False) -> Wiring:
        p = self.need_project()
        name = name or "main"
        if name not in self.wirings or (must_exist and self.wirings[name].doc["revision"] == 0
                                         and not self.wirings[name].doc["parts"]):
            self.wirings[name] = Wiring.load(p.root, name, must_exist)
        return self.wirings[name]

    async def wiring_list(self) -> dict[str, Any]:
        d = self.need_project().root / "wiring"
        names = sorted({f.name.split(".")[0] for f in d.glob("*.wiring.json")}
                       | {f.name.split(".")[0] for f in d.glob("*.diagram.json")}) \
            if d.is_dir() else []
        doc = Path(__file__).resolve().parents[3] / "docs" / "WIRING.md"
        return {"wirings": names, "dir": str(d), "file": "<dir>/<name>.wiring.json",
                "doc": str(doc), "example": {
                    "name": "mini", "board": "nano",
                    "parts": [{"type": "wokwi-arduino-nano", "id": "nano"},
                              {"type": "wokwi-led", "id": "led1"}],
                    "wires": [{"from": "led1:A", "to": "nano:4"}, ["led1:C", "nano:GND.1"]]},
                "board_is": "the id of the board part",
                "part_types": sorted(WIRING_PART_TYPES)}

    async def wiring_get(self, name: str | None = None) -> dict[str, Any]:
        """A named wiring must exist (an error says where and how to create it). With no
        name, a missing "main" comes back empty for the editor to start from."""
        w = self._wiring(name, must_exist=name is not None)
        return {**w.doc, "path": str(w.path), "exists": w.path.exists()}

    async def wiring_op(self, op: str, name: str | None = None, **args: Any) -> dict[str, Any]:
        w = self._wiring(name)
        out = w.apply(op, **args)
        await self.notify_project(self.need_project().root, "wiring.changed",
                                  {"name": w.doc["name"], "revision": out["revision"]})
        return out

    async def wiring_undo(self, name: str | None = None) -> dict[str, Any]:
        w = self._wiring(name)
        out = w.undo()
        await self.notify_project(self.need_project().root, "wiring.changed",
                                  {"name": w.doc["name"], "revision": out["revision"]})
        return out

    async def wiring_redo(self, name: str | None = None) -> dict[str, Any]:
        w = self._wiring(name)
        out = w.redo()
        await self.notify_project(self.need_project().root, "wiring.changed",
                                  {"name": w.doc["name"], "revision": out["revision"]})
        return out

    # -- firmware -------------------------------------------------------------
    async def fw_list(self) -> dict[str, Any]:
        return {"firmware": firmware.list_all(self.need_project().root)}

    async def fw_read(self, name: str, file: str) -> dict[str, Any]:
        return {"name": name, "file": file, "text": firmware.read(self.need_project().root, name, file)}

    async def fw_write(self, name: str, file: str, text: str) -> dict[str, Any]:
        return firmware.write(self.need_project().root, name, file, text)

    async def fw_build(self, name: str, board: str = "wokwi-arduino-uno") -> dict[str, Any]:
        p = self.need_project()
        await self.notify("fw.log", {"name": name, "text": f"building {name} for {board}\n"})
        res = await asyncio.to_thread(firmware.build, p.root, name, board)
        await self.notify("fw.log", {"name": name, "text": res.get("log", "")})
        return res

    # -- simulation (Run stage) --------------------------------------------
    def _need_sim(self) -> Run:
        if self.sim is None:
            raise RpcError("validation", "no simulation running; call sim.start")
        return self.sim

    async def sim_start(self, firmware_name: str | None = None, wiring: str | None = None,
                        speed: float = 1.0, build: bool = True, paused: bool = False,
                        **kw: Any) -> dict[str, Any]:
        """Build (if asked) and run firmware on the wiring diagram's board.

        `firmware` is accepted as an alias of `firmware_name` (the app's mock uses it).
        """
        p = self.need_project()
        name = firmware_name or kw.get("firmware")
        if not name:
            raise RpcError("validation", "sim.start needs firmware (a firmware/<name> folder)")
        w = self._wiring(wiring, must_exist=True)
        board_part = next((x for x in w.doc["parts"] if x["id"] == w.doc.get("board")), None)
        if board_part is None:
            boards = [x["id"] for x in w.doc["parts"] if x["type"] in WIRING_BOARDS]
            raise RpcError("validation", f"wiring {w.doc['name']!r} has no board: set \"board\" "
                                         f"to one of the board parts {boards or '(none; add one)'}")
        board_type = board_part["type"]
        try:
            fw_kind = firmware.kind(p.root, name, board_type)
        except firmware.FirmwareError as e:
            raise RpcError("validation", str(e)) from e
        res = await self.fw_build(name, board_type) if (build or fw_kind == "micropython") \
            else None
        if res is not None and not res["ok"]:
            raise RpcError("validation", "firmware build failed",
                           {"diagnostics": res["diagnostics"], "log": res.get("log", "")[-1500:]})
        import base64
        if fw_kind == "micropython":
            assert res is not None
            key = "bin_b64" if res["image"].endswith(".bin") else "uf2_b64"
            load = {key: base64.b64encode(Path(res["image"]).read_bytes()).decode(),
                    "script": firmware.read(p.root, name, "main.py")}
        else:
            img = firmware.image_path(p.root, name, board_type)
            if not img.exists():
                raise RpcError("validation", f"no build of {name} for {board_type}; call fw.build")
            load = {"hex": img.read_text()} if img.suffix == ".hex" \
                else {"uf2_b64": base64.b64encode(img.read_bytes()).decode(), "kind": "arduino"}
        if self.sim is not None:
            await self.sim.stop()
        self._run_seq += 1
        run = Run(f"sim-{self._run_seq:04d}", self.notify)
        run.firmware = name  # type: ignore[attr-defined]
        run.board_type = board_type  # type: ignore[attr-defined]
        await run.start(w.doc, load)
        if not paused:  # paused: loaded and held at t = 0 for a caller that owns the clock
            await run.send({"op": "start", "speed": speed})
        self.sim = run
        return {"run_id": run.run_id, "board": w.doc["board"],
                **({"warnings": w.doc["warnings"]} if w.doc.get("warnings") else {})}

    async def sim_inputs(self, wiring: str | None = None) -> list[dict[str, Any]]:
        """The controls a running simulation of this diagram accepts, per part."""
        from .wiring import _NICE, CONTROLS, part_board_pins
        w = self._wiring(wiring, must_exist=True)
        out = []
        for p in w.doc["parts"]:
            if p["type"] not in CONTROLS:
                continue
            pins = part_board_pins(w.doc, p["id"])
            label = f"{_NICE.get(p['type'], p['type'])} on {'/'.join(pins)}" if pins \
                else f"{_NICE.get(p['type'], p['type'])} (not wired to the board)"
            out.append({"part": p["id"], "type": p["type"], "label": label, "board_pins": pins,
                        "controls": CONTROLS[p["type"]]})
        return out

    async def sim_pause(self) -> dict[str, Any]:
        await self._need_sim().send({"op": "pause"})
        return {"ok": True}

    async def sim_resume(self, speed: float | None = None) -> dict[str, Any]:
        await self._need_sim().send({"op": "start", **({"speed": speed} if speed else {})})
        return {"ok": True}

    async def sim_reset(self) -> dict[str, Any]:
        await self._need_sim().send({"op": "reset"})
        return {"ok": True}

    async def sim_step(self, seconds: float, pins: list[str] | None = None,
                       inputs: list[dict[str, Any]] | None = None,
                       sub: float | None = None, trace: dict[str, Any] | None = None,
                       watch: list[str] | None = None) -> dict[str, Any]:
        """Advance exactly `seconds` of simulated time.

        With `pins` this is the lockstep call for co-simulation (anvil-motion): `inputs`
        apply at the start of the step, and the reply is {t_sim, pins: {pin: {level,
        duty over the step, last_pulse_us (last COMPLETE high pulse, held across steps
        without edges; null before the first), edges: [[t, level]] capped at 64 with
        edges_truncated}}}. Free-running stops on the first such call: the caller owns
        the clock and the emulator holds still between calls. The ESP32 cannot do this.
        With `sub` (seconds a whole multiple of it, sub >= 0.5 ms) the reply also has
        `steps`: one summary per sub-step, bit-identical to separate calls of `sub`
        seconds when nothing flows back (anvil-motion's one-way coupling).
        Without `pins`: the old behaviour (one display frame is pushed)."""
        if seconds <= 0 or seconds > 60:
            raise RpcError("validation", "seconds must be in (0, 60]")
        if pins is None:
            await self._need_sim().send({"op": "step", "seconds": seconds})
            return {"ok": True}
        run = self._need_sim()
        if not trace and not watch:
            return await run.pstep(seconds, pins, inputs, sub)
        # line trace and global watch (AVR): names and addresses come from the build's ELF
        from . import trace as tr
        p = self.need_project()
        fw = getattr(run, "firmware", None)
        elf = p.root / ".anvil-circuits" / "build" / str(fw) / f"{fw}.ino.elf"
        avr = getattr(run, "board_type", "") in ("wokwi-arduino-uno", "wokwi-arduino-nano")
        if not fw or not avr or not elf.exists():
            raise RpcError("validation", "trace/watch need an Arduino (AVR) build of the running firmware")
        try:
            wl, types = tr.resolve_watch(elf, watch or [])
        except tr.TraceError as e:
            raise RpcError("validation", str(e)) from None
        every = int((trace or {}).get("every", 64)) if trace is not None else None
        r = await run.pstep(seconds, pins, inputs, sub, every, wl)
        if "pc_hits" in r:
            r["lines"] = await asyncio.to_thread(tr.lines, elf, r.pop("pc_hits"),
                                                 p.root / "firmware" / str(fw))
        if "vars_raw" in r:
            r["vars"] = tr.decode_vars(r.pop("vars_raw"), types)
        return r

    async def sim_stats(self) -> dict[str, Any]:
        st = await self._need_sim().stats()
        self.last_stats = {**st, "run_id": self._need_sim().run_id}
        return self.last_stats

    async def sim_stop(self) -> dict[str, Any]:
        if self.sim is not None:
            try:
                await self.sim_stats()
            except Exception:  # a crashed runtime has no stats; the run is still stopped
                pass
            await self.sim.stop()
            self.sim = None
        return {"ok": True}

    async def sim_input(self, part: str, control: str, value: Any,
                        at_s: float | None = None) -> dict[str, Any]:
        """Apply an input now, or at simulated time at_s (queued in the runtime)."""
        await self._need_sim().send({"op": "input", "part": part, "control": control,
                                     "value": value, "at_s": at_s})
        return {"ok": True}

    async def sim_script(self, seconds: float, inputs: list[dict[str, Any]] | None = None,
                         expect: list[dict[str, Any]] | None = None, wiring: str | None = None,
                         **kw: Any) -> dict[str, Any]:
        """Run firmware for exactly `seconds` of simulated time with timed inputs, then judge.

        inputs: [{at_s, part, control, value}]. expect: [{serial: regex}] (anywhere in
        the run's output) or [{led: {id, min, max}, from_s?, to_s?}] (on-time fraction
        over that window of simulated time). AVR and RP2040 run as fast as the CPU
        allows; the ESP32 runs in real time, so a 10 s script takes 10 s there.
        """
        if seconds <= 0 or seconds > 600:
            raise RpcError("validation", "seconds must be in (0, 600]")
        start = await self.sim_start(wiring=wiring, speed=1000.0, **kw)
        run = self._need_sim()
        for i in inputs or []:
            await run.send({"op": "input", "part": i["part"], "control": i["control"],
                            "value": i["value"], "at_s": i.get("at_s", 0)})
        got = await run.until(seconds, wall_timeout=max(60.0, seconds * 20))
        await self.sim_stop()
        frames = got["frames"]
        serial = "".join(f.get("serial", "") for f in frames)
        results = []
        for e in expect or []:
            if "serial" in e:
                m = re.search(e["serial"], serial)
                results.append({**e, "passed": bool(m), "match": m.group(0) if m else None})
            elif "led" in e:
                lo, hi = e.get("from_s", 0.0), e.get("to_s", seconds)
                num = den = 0.0
                prev = 0.0
                for f in frames:
                    t = f.get("t_sim", 0.0)
                    dt = t - prev
                    mid = (t + prev) / 2
                    prev = t
                    if lo <= mid <= hi and dt > 0:
                        num += f.get("leds", {}).get(e["led"]["id"], 0.0) * dt
                        den += dt
                b = num / den if den else None
                ok = b is not None and e["led"].get("min", 0) <= b <= e["led"].get("max", 1)
                results.append({**e, "passed": ok, "brightness": b})
            else:
                raise RpcError("validation", f"unknown expectation {e}")
        last = got["last"]
        return {"run_id": start["run_id"], "t_sim": last.get("t_sim"), "state": last.get("state"),
                "serial": serial[-4000:], "leds": last.get("leds", {}),
                "servos": last.get("servos", {}), "expect": results,
                "passed": all(r["passed"] for r in results),
                **({"warnings": start["warnings"]} if start.get("warnings") else {})}

    async def sim_serial_write(self, text: str) -> dict[str, Any]:
        await self._need_sim().send({"op": "serial", "text": text})
        return {"ok": True}

    async def sim_pins(self, on: bool) -> dict[str, Any]:
        await self._need_sim().send({"op": "pins", "on": on})
        return {"ok": True}

    async def sim_expect(self, serial: str | None = None, led: dict[str, Any] | None = None,
                         timeout_s: float = 5.0) -> dict[str, Any]:
        """Test assertion for agents and CI; timeout is in SIMULATED seconds."""
        if serial is None and led is None:
            raise RpcError("validation", "sim.expect needs serial and/or led")
        return await self._need_sim().expect(serial, led, timeout_s)

    async def power_table(self, source: str = "run", supplies: dict[str, float] | None = None,
                          board_supply_net: str | None = None,
                          duty: dict[str, float] | None = None) -> dict[str, Any]:
        """Power per component, each with its basis.

        source "run": circuit power weighted by the pin duties of the last firmware run
        (or `duty` given explicitly) plus the board from datasheet estimates.
        source "estimate": the same with every MCU pin low (no run needed).
        source "worst": every MCU output pin high (duty 1): everything switched on, the
        thermal design case; MCU pins that are inputs in the real firmware are driven too.
        supplies: external supply nets, e.g. {"+12V": 12}; board_supply_net: which of
        them feeds the MCU board's regulator (VIN).
        """
        p = self.need_project()
        if source not in ("run", "estimate", "worst"):
            raise RpcError("validation", "source must be 'run', 'estimate' or 'worst' (spice "
                                         "power comes with spice.result)")
        if source == "run" and duty is None:
            if self.sim is not None:
                await self.sim_stats()
            if self.last_stats is None:
                raise RpcError("validation", "no firmware run yet: run sim.start/sim.script, "
                                             "or pass duty")
            duty = self.last_stats["duty"]
        if source == "worst":
            duty = await asyncio.to_thread(power.all_pins_high, p)
        try:
            res = await asyncio.to_thread(power.table, p, duty if source in ("run", "worst") else {},
                                          supplies or {}, board_supply_net,
                                          {"run": "run", "estimate": "spice", "worst": "worst"}[source])
        except power.PowerError as e:
            raise RpcError("validation", str(e)) from None
        res["source"] = source
        if source == "run" and self.last_stats:
            res["run"] = {k: self.last_stats.get(k) for k in ("run_id", "t_sim", "span_s")}
        return res

    async def _mark_links_stale(self, proj: Project, ev: dict[str, Any]) -> None:
        """A saved board whose hash differs from the pushed one makes its links stale
        in anvil. Only if the engine's open project is the one the link was pushed into;
        an unreachable engine is fine (anvil compares hashes itself on the next push)."""
        rec_file = proj.root / ".anvil-circuits" / "links.json"
        if not rec_file.exists():
            return
        recs = json.loads(rec_file.read_text())
        h = anvil_link.board_hash(proj.board)
        for link_id, r in recs.items():
            if r.get("board") != ev["file"] or r.get("hash") == h:
                continue
            try:
                async with anvil_link.Engine(r["engine"]) as e:
                    cur = await e.call("project.get")
                    if cur.get("name") != r.get("engine_project"):
                        continue
                    await e.call("link.mark_stale", id=link_id, source_hash=h)
                await self.notify_project(proj.root, "link.stale", {"link": link_id})
            except (anvil_link.LinkError, OSError):
                pass

    # -- link to anvil (anvil CONTRACT section 40) ------------------------------
    def _engine_url(self, engine: str | None) -> str:
        return engine or os.environ.get("ANVIL_CIRCUITS_ENGINE", anvil_link.ENGINE_URL)

    _POWER_ARGS = ("source", "supplies", "board_supply_net", "duty")

    async def _link_power(self, power_table: dict[str, Any] | None, **kw: Any) -> dict[str, Any]:
        """Power for a link call: the given table, or power.table with only its own args.
        Unknown keys are refused here, not forwarded (link.plan {engine} used to crash
        inside power.table)."""
        if power_table is not None:
            return power_table
        extra = sorted(set(kw) - set(self._POWER_ARGS))
        if extra:
            raise RpcError("validation", f"unknown parameter(s) {extra}; power.table takes "
                                         f"{list(self._POWER_ARGS)}")
        return await self.power_table(**kw)

    async def link_plan(self, link_id: str, power_table: dict[str, Any] | None = None,
                        min_power_W: float = 0.01, include: list[str] | None = None,
                        engine: str | None = None, **power_kw: Any) -> dict[str, Any]:
        """Dry run of link.push: the parts and parameters that would go to anvil, and why
        each other component is left out. Changes nothing."""
        p = self.need_project()
        pt = await self._link_power(power_table, **power_kw)
        pl = await asyncio.to_thread(anvil_link.plan, p.board, link_id, pt, min_power_W, include)
        return {"parts": pl.parts, "parameters": pl.parameters, "basis": pl.basis,
                "skipped": pl.skipped, "frame": pl.frame}

    async def link_push(self, link_id: str, anvil_project_dir: str | None = None,
                        engine: str | None = None, power_table: dict[str, Any] | None = None,
                        min_power_W: float = 0.01, include: list[str] | None = None,
                        label: str | None = None, **power_kw: Any) -> dict[str, Any]:
        """Create or update the link in the anvil engine's open project: one history entry.
        Only on the user's Update (or an agent proposal the user accepted)."""
        p = self.need_project()
        pt = await self._link_power(power_table, **power_kw)
        url = self._engine_url(engine)
        rel = os.path.relpath(p.board, anvil_project_dir) if anvil_project_dir else str(p.board)
        res = await anvil_link.push(p.board, link_id, pt, url, rel, label, min_power_W, include)
        rec_file = p.root / ".anvil-circuits" / "links.json"
        recs = json.loads(rec_file.read_text()) if rec_file.exists() else {}
        recs[link_id] = {"engine": url, "engine_project": res["engine_project"],
                         "board": p.board.name, "hash": anvil_link.board_hash(p.board)}
        rec_file.write_text(json.dumps(recs, indent=1))
        return res

    async def link_study_template(self, link_id: str, power_table: dict[str, Any] | None = None,
                                  min_power_W: float = 0.01, include: list[str] | None = None,
                                  h: str = "10 W/(m^2*K)", ambient: str = "298.15 K",
                                  engine: str | None = None, **power_kw: Any) -> dict[str, Any]:
        """A steady heat study (and the regions it needs) for the linked parts. Returned,
        not written: putting it in the anvil project is the user's or agent's proposal."""
        p = self.need_project()
        pt = await self._link_power(power_table, **power_kw)
        pl = await asyncio.to_thread(anvil_link.plan, p.board, link_id, pt, min_power_W, include)
        return {"study": anvil_link.study_template(pl, link_id, h, ambient),
                "regions": anvil_link.regions_for(pl, link_id)}

    async def link_temperatures(self, link_id: str, study: str, engine: str | None = None,
                                sensor: str | None = None, heater: str | None = None,
                                **power_kw: Any) -> dict[str, Any]:
        """Temperatures per linked component from a solved anvil study; optionally the
        Run stage heater coupling (R_th) that makes the sensor read what the board would."""
        res = await anvil_link.temperatures(link_id, study, self._engine_url(engine))
        self.session.last_temperatures = res  # type: ignore[attr-defined]
        if sensor and heater:
            pt = await self._link_power(None, **power_kw)
            res["run_stage"] = anvil_link.run_stage_coupling(res, pt, sensor, heater)
        return res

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
        await svc.project_open(project)  # default session; new connections start on it
    async with serve(svc.connection, host, port, max_size=64 * 2**20):
        print(f"anvil-circuits: listening on ws://{host}:{port}", file=sys.stderr, flush=True)
        await svc.watch()
