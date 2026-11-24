#!/usr/bin/env bash
# Regenerate the heater showcase: schematic (our Python), then the board (KiCad's Python).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
H="${ANVIL_CIRCUITS_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/anvil-circuits}"
py="$repo/service/.venv/bin/python"
"$py" -P "$here/gen_kicad.py"
nets="$(mktemp)"
trap 'rm -f "$nets"' EXIT
(cd "$here" && "$py" -P - "$nets" <<'PY'
import json, sys
sys.path.insert(0, ".")
from anvil_circuits import kicad
import gen_kicad
nl = kicad.netlist("heater.kicad_sch")
nets = {}
for (ref, pin), net in nl.pin_nets.items():
    nets.setdefault(ref, {})[pin] = net
paths = {ref: "/" + gen_kicad.uid("sym", ref) for ref in nets}
values = {ref: c["value"] for ref, c in nl.components.items()}
json.dump({"nets": nets, "paths": paths, "values": values}, open(sys.argv[1], "w"))
PY
)
(cd "$here" && "$H/kicad/app/AppRun" python3.11 -P gen_pcb.py "$nets" "$H/kicad/app/share/kicad/footprints" heater.kicad_pcb)
