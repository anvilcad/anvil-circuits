#!/usr/bin/env bash
# install | remove the circuitsd systemd user unit, pointing at this checkout.
# circuitsd itself is small (parsing, JSON-RPC); its heavy children (KiCad,
# ngspice, emulators) carry their own caps, so the unit cap is modest.
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
dir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
unit="$dir/anvil-circuits.service"
state=$(systemctl --user is-system-running 2>/dev/null || true)
have_systemd() { [[ $state == running || $state == degraded ]]; }
# ANVIL_CIRCUITS_NO_UNIT=1: sandbox installs (scratch XDG dirs) skip the unit, because
# systemd reads the real ~/.config, not the scratch one.
if [ -n "${ANVIL_CIRCUITS_NO_UNIT:-}" ]; then echo "anvil-circuits: unit skipped (ANVIL_CIRCUITS_NO_UNIT)" >&2; exit 0; fi
case ${1:-install} in
  install)
    if ! have_systemd; then echo "anvil-circuits: no systemd user manager; start it with: anvil-circuits serve" >&2; exit 0; fi
    mkdir -p "$dir"
    cat > "$unit" <<UNIT
[Unit]
Description=anvil-circuits service (circuitsd, ws://127.0.0.1:7880)

[Service]
ExecStart=$repo/service/.venv/bin/anvil-circuits serve
Restart=on-failure
MemoryMax=512M
MemorySwapMax=0
Environment=ANVIL_CIRCUITS_HOME=${ANVIL_CIRCUITS_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/anvil-circuits}

[Install]
WantedBy=default.target
UNIT
    systemctl --user daemon-reload
    systemctl --user enable --now anvil-circuits.service >/dev/null 2>&1
    systemctl --user restart anvil-circuits.service
    echo "anvil-circuits: unit installed and (re)started" >&2 ;;
  remove)
    if have_systemd; then systemctl --user disable --now anvil-circuits.service >/dev/null 2>&1 || true; fi
    rm -f "$unit"; have_systemd && systemctl --user daemon-reload || true
    echo "anvil-circuits: unit removed" >&2 ;;
esac
