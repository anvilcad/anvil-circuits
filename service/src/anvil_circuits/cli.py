"""Command-line interface for anvil-circuits.

stdout carries only real output (JSON for `view`/`inspect`); progress,
warnings and errors go to stderr.
Exit codes: 0 success, 1 an operation failed, 2 usage error.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from typing import NoReturn

from . import __version__, kicad
from .project import Project, ProjectError


class _UsageError(Exception):
    pass


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _UsageError(message)


def _build_parser() -> argparse.ArgumentParser:
    p = _ArgumentParser(prog="anvil-circuits",
                        description="Electronics service for anvil: KiCad views, circuit "
                                    "simulation and MCU emulation over JSON-RPC.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("-q", "--quiet", action="store_true", help="suppress non-error output")
    sub = p.add_subparsers(dest="cmd", required=True, parser_class=_ArgumentParser)

    s = sub.add_parser("serve", help="run circuitsd (JSON-RPC over WebSocket)")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=7880)
    s.add_argument("--project", help="open this KiCad project at start")

    sub.add_parser("status", help="show which external tools are found")

    v = sub.add_parser("view", help="print a sheet or board hit-map as JSON")
    v.add_argument("project", help="project directory or .kicad_pro")
    g = v.add_mutually_exclusive_group(required=True)
    g.add_argument("--sheet", help="sheet file relative to the project (root sheet: '.')")
    g.add_argument("--board", action="store_true")
    v.add_argument("--no-nets", action="store_true", help="skip KiCad's netlist (no KiCad call)")

    i = sub.add_parser("inspect", help="print one component's details as JSON")
    i.add_argument("project")
    i.add_argument("ref")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except _UsageError as exc:
        print(f"anvil-circuits: error: {exc}", file=sys.stderr)
        return 2

    try:
        if args.cmd == "serve":
            from .server import run
            try:
                asyncio.run(run(args.host, args.port, args.project))
            except KeyboardInterrupt:
                pass
            return 0
        if args.cmd == "status":
            try:
                cli = kicad.kicad_cli()
                print(f"kicad-cli: {' '.join(cli)} ({kicad.version()})")
            except kicad.KiCadError as e:
                print(f"kicad-cli: missing ({e})")
                return 1
            return 0
        if args.cmd == "view":
            proj = Project.open_file(args.project)
            if args.board:
                out = proj.board_hitmap()
            else:
                sheet = proj.schematic.name if args.sheet in (".", "") else args.sheet
                out = proj.sheet_hitmap(sheet, nets=not args.no_nets)
            json.dump(out, sys.stdout)
            print()
            return 0
        if args.cmd == "inspect":
            from .server import Service
            svc = Service()
            svc.project = Project.open_file(args.project)
            json.dump(asyncio.run(svc.inspect(args.ref)), sys.stdout, indent=1)
            print()
            return 0
    except (ProjectError, kicad.KiCadError, FileNotFoundError) as exc:
        print(f"anvil-circuits: error: {exc}", file=sys.stderr)
        return 1
    return 2
