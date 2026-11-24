"""The board runtime child process (Node, runtime/src/main.ts).

circuitsd spawns one runtime per running simulation, under a memory cap,
and talks JSON lines over its stdin/stdout (protocol in main.ts). Frames
come back about 30 times a second and are relayed to clients as
`sim.frame` notifications with the run id added.

The runtime is a separate process for the same reason ngspice is: a firmware
that wedges the emulator, or an emulator bug, must not stall the service.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from . import limits

Notify = Callable[[str, dict[str, Any]], Awaitable[None]]


class RuntimeError_(RuntimeError):
    """The runtime is missing or did not respond."""


def runtime_main() -> Path:
    env = os.environ.get("ANVIL_CIRCUITS_RUNTIME")
    if env:
        return Path(env)
    # service/src/anvil_circuits/runtime.py -> repo/runtime/src/main.ts
    return Path(__file__).resolve().parents[3] / "runtime" / "src" / "main.ts"


class Run:
    def __init__(self, run_id: str, notify: Notify) -> None:
        self.run_id = run_id
        self.notify = notify
        self.proc: asyncio.subprocess.Process | None = None
        self.reader: asyncio.Task[None] | None = None
        self.loaded = asyncio.get_event_loop().create_future()
        self.last: dict[str, Any] = {}
        self.serial_log = ""
        self.waiters: list[tuple[Callable[[dict[str, Any]], bool], asyncio.Future[Any]]] = []
        self.error: str | None = None
        self.stats_fut: asyncio.Future[Any] | None = None
        self.pstep_fut: asyncio.Future[Any] | None = None

    async def start(self, wiring: dict[str, Any], load: dict[str, Any]) -> None:
        """load: {"hex": text} for AVR, {"uf2_b64": ..., "script": ...} for RP2040."""
        node = shutil.which("node")
        if not node:
            raise RuntimeError_("node not found on PATH")
        main = runtime_main()
        if not main.exists():
            raise RuntimeError_(f"runtime not found at {main}")
        cmd = limits.capped([node, str(main)], limits.EMULATOR_MEMORY)
        self.proc = await asyncio.create_subprocess_exec(
            *cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, cwd=main.parent.parent, limit=64 * 2**20)
        self.reader = asyncio.create_task(self._read())
        await self.send({"op": "load", "wiring": wiring, **load})
        await asyncio.wait_for(self.loaded, 15)

    async def send(self, cmd: dict[str, Any]) -> None:
        if not self.proc or self.proc.stdin is None or self.proc.returncode is not None:
            raise RuntimeError_(f"run {self.run_id} is not running")
        self.proc.stdin.write((json.dumps(cmd) + "\n").encode())
        await self.proc.stdin.drain()

    async def _read(self) -> None:
        assert self.proc and self.proc.stdout
        async for raw in self.proc.stdout:
            try:
                ev = json.loads(raw)
            except json.JSONDecodeError:
                continue
            kind = ev.pop("ev", None)
            if kind == "loaded" and not self.loaded.done():
                self.loaded.set_result(ev)
            elif kind == "error":
                self.error = ev.get("message")
                if self.pstep_fut is not None and not self.pstep_fut.done():
                    self.pstep_fut.set_exception(RuntimeError_(self.error or "step failed"))
                if not self.loaded.done():
                    self.loaded.set_exception(RuntimeError_(self.error or "load failed"))
                await self.notify("sim.error", {"run_id": self.run_id, "message": self.error})
            elif kind == "pstep":
                if self.pstep_fut is not None and not self.pstep_fut.done():
                    self.pstep_fut.set_result(ev)
            elif kind == "stats":
                if self.stats_fut is not None and not self.stats_fut.done():
                    self.stats_fut.set_result(ev)
            elif kind == "frame":
                self.last = ev
                self.serial_log = (self.serial_log + ev.get("serial", ""))[-65536:]
                await self.notify("sim.frame", {"run_id": self.run_id, **ev})
                for pred, fut in list(self.waiters):
                    if not fut.done() and pred(ev):
                        fut.set_result(ev)
        rc = await self.proc.wait()
        err = ""
        if self.proc.stderr:
            err = (await self.proc.stderr.read()).decode(errors="replace")[-2000:]
        if not self.loaded.done():
            self.loaded.set_exception(RuntimeError_(f"runtime exited {rc}: {err}"))
        await self.notify("sim.frame", {"run_id": self.run_id, **self.last, "state": "halted",
                                        "reason": f"runtime exited {rc}" + (f": {err}" if err else "")})
        for _, fut in self.waiters:
            if not fut.done():
                fut.set_exception(RuntimeError_(f"runtime exited {rc}"))

    async def expect(self, serial: str | None, led: dict[str, Any] | None,
                     timeout_s: float) -> dict[str, Any]:
        """Wait until serial output matches `serial` (regex) and/or an LED's brightness is in
        [min, max], measured in SIMULATED seconds from now. Returns what was seen."""
        t0 = float(self.last.get("t_sim", 0.0))
        start_len = len(self.serial_log)
        rx = re.compile(serial) if serial else None
        seen = {"serial": ""}

        # LED brightness in one ~33 ms frame is 0 or 1 for a slow blink; window_s
        # averages the on-time over the trailing window of simulated time instead.
        window = float(led.get("window_s", 0.0)) if led else 0.0
        hist: list[tuple[float, float, float]] = []  # (t_start, t_end, brightness)
        prev_t = [t0]

        def led_value(f: dict[str, Any]) -> float | None:
            b = f.get("leds", {}).get(led["id"]) if led else None
            t = float(f.get("t_sim", 0.0))
            if b is not None:
                hist.append((prev_t[0], t, b))
            prev_t[0] = t
            if b is None or window <= 0:
                return b
            if t - t0 < window:
                return None  # not enough history yet
            lo = t - window
            num = sum(bb * (min(e, t) - max(s_, lo)) for s_, e, bb in hist if e > lo)
            return num / window

        cur = {"led": None}

        def pred(f: dict[str, Any]) -> bool:
            seen["serial"] = self.serial_log[start_len:]
            ok = True
            if rx is not None:
                ok = ok and bool(rx.search(seen["serial"]))
            if led is not None:
                b = led_value(f)
                cur["led"] = b
                ok = ok and b is not None and led.get("min", 0) <= b <= led.get("max", 1)
            return ok or f.get("t_sim", 0) - t0 > timeout_s

        fut: asyncio.Future[Any] = asyncio.get_event_loop().create_future()
        self.waiters.append((pred, fut))
        try:
            f = await fut
        finally:
            self.waiters = [w for w in self.waiters if w[1] is not fut]
        led_ok = led is None or (cur["led"] is not None
                                 and led.get("min", 0) <= cur["led"] <= led.get("max", 1))
        matched = (rx is None or bool(rx.search(seen["serial"]))) and led_ok
        return {"passed": bool(matched), "t_sim": f.get("t_sim"), "waited_s": f.get("t_sim", 0) - t0,
                "serial": seen["serial"][-4000:], "leds": f.get("leds", {}),
                **({"led_value": cur["led"]} if led is not None else {})}

    async def until(self, t_sim: float, wall_timeout: float) -> dict[str, Any]:
        """Wait for the first frame at or past simulated time t_sim, collecting frames."""
        frames: list[dict[str, Any]] = []

        def pred(f: dict[str, Any]) -> bool:
            frames.append(f)
            return f.get("t_sim", 0) >= t_sim or f.get("state") in ("crashed", "halted")

        fut: asyncio.Future[Any] = asyncio.get_event_loop().create_future()
        self.waiters.append((pred, fut))
        try:
            last = await asyncio.wait_for(fut, wall_timeout)
        finally:
            self.waiters = [w for w in self.waiters if w[1] is not fut]
        return {"last": last, "frames": frames}

    async def pstep(self, seconds: float, pins: list[str],
                    inputs: list[dict[str, Any]] | None = None,
                    sub: float | None = None, every: int | None = None,
                    watch: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Lockstep: inputs at the start, exactly `seconds`, then a per-pin summary
        (and, with `sub`, one summary per sub-step)."""
        self.pstep_fut = asyncio.get_event_loop().create_future()
        await self.send({"op": "pstep", "seconds": seconds, "pins": pins, "inputs": inputs or [],
                         **({"sub": sub} if sub else {}),
                         **({"trace": {"every": every}} if every else {}),
                         **({"watch": watch} if watch else {})})
        return await asyncio.wait_for(self.pstep_fut, 60)

    async def stats(self) -> dict[str, Any]:
        """Pin duties since the start of the run: {t_sim, span_s, duty: {pin: fraction}}."""
        self.stats_fut = asyncio.get_event_loop().create_future()
        await self.send({"op": "stats"})
        return await asyncio.wait_for(self.stats_fut, 10)

    async def stop(self) -> None:
        if self.proc and self.proc.returncode is None:
            try:
                await self.send({"op": "quit"})
                await asyncio.wait_for(self.proc.wait(), 3)
            except Exception:
                self.proc.kill()
