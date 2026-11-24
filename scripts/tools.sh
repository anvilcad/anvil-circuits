#!/usr/bin/env bash
# External tools for anvil-circuits: install | update | remove | status.
#
# Everything goes under $ANVIL_CIRCUITS_HOME (default
# $XDG_DATA_HOME/anvil-circuits). Nothing here is a system package, and user
# projects never live under that directory, so update and remove cannot touch
# them. Each component records the version it installed in <dir>/VERSION and
# is skipped when that matches scripts/tools.lock, so rerunning is cheap and
# an `ownbox rollback` (which reruns an older revision's update) just
# reinstalls the older pinned version beside nothing it could corrupt.
#
# Heavy steps run under a systemd user scope with a memory cap: the box
# these run on is shared, and an AppImage extraction or a QEMU build can
# otherwise take a large share of RAM.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(dirname "$here")"
# shellcheck source=tools.lock
source <(grep -E '^[A-Z0-9_]+=' "$here/tools.lock" | sed 's/[[:space:]]*#.*$//')
H="${ANVIL_CIRCUITS_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/anvil-circuits}"
mkdir -p "$H/cache"
# Per-step memory caps; override when the box is busy (each step gets its own
# scope, so a cap on the calling shell does not reach them).
CAP_KICAD=${ANVIL_CIRCUITS_CAP_KICAD:-1500M}
CAP_NGSPICE=${ANVIL_CIRCUITS_CAP_NGSPICE:-1G}
CAP_ESP32=${ANVIL_CIRCUITS_CAP_ESP32:-2G}
log() { printf 'anvil-circuits tools: %s\n' "$*" >&2; }
tty_yes() {  # tty_yes "question" default(y|n) -> 0 for yes. No TTY: the default.
  local q=$1 def=$2 a
  if [ -t 0 ]; then
    printf '%s [%s] ' "$q" "$([ "$def" = y ] && echo Y/n || echo y/N)" >&2; read -r a || a=
    a=${a:-$def}; [[ $a == [yY]* ]]
  else
    [ "$def" = y ]
  fi
}
capped() {  # capped MEM cmd... ; runs uncapped if there is no systemd user manager
  local mem=$1 state; shift
  state=$(systemctl --user is-system-running 2>/dev/null || true)
  # ANVIL_CIRCUITS_IN_SCOPE=1: the caller already runs us in a capped scope
  # (used to measure a whole install's peak); do not start nested scopes.
  if [ -n "${ANVIL_CIRCUITS_IN_SCOPE:-}" ]; then "$@"; return; fi
  if command -v systemd-run >/dev/null && [[ $state == running || $state == degraded ]]; then
    systemd-run --user --scope --quiet --collect -p "MemoryMax=$mem" -p MemorySwapMax=0 -- "$@"
  else
    log "no systemd user manager: running without a memory cap"; "$@"
  fi
}
fetch() {  # fetch URL SHA256 OUT
  local url=$1 sum=$2 out=$3
  if [ -f "$out" ] && echo "$sum  $out" | sha256sum -c --quiet 2>/dev/null; then return 0; fi
  log "downloading $(basename "$out")"
  curl -fsSL --retry 3 -o "$out.part" "$url"
  if [ "$sum" != "-" ]; then
    echo "$sum  $out.part" | sha256sum -c --quiet || { rm -f "$out.part"; log "checksum mismatch: $url"; return 1; }
  fi
  mv "$out.part" "$out"
}
installed() { [ -f "$1/VERSION" ] && [ "$(cat "$1/VERSION")" = "$2" ]; }

kicad() {
  local d="$H/kicad" v="$KICAD_VERSION"
  if installed "$d" "$v" && [ -x "$d/app/AppRun" ]; then log "KiCad $v present"; return; fi
  mkdir -p "$d"
  local tar="$H/cache/kicad-$v-lite.AppImage.tar" img="$H/cache/kicad-$v-lite.AppImage"
  if ! { [ -f "$img" ] && echo "$KICAD_APPIMAGE_SHA256  $img" | sha256sum -c --quiet 2>/dev/null; }; then
    fetch "$KICAD_URL" - "$tar"
    tar -xf "$tar" -C "$H/cache" && mv "$H/cache/kicad-$v-x86_64-lite.AppImage" "$img" && rm -f "$tar"
  fi
  echo "$KICAD_APPIMAGE_SHA256  $img" | sha256sum -c --quiet \
    || { log "KiCad AppImage checksum mismatch; refusing to extract"; return 1; }
  chmod +x "$img"
  # Extracted, not run as an AppImage: each AppImage call mounts its image
  # with dwarfs, and that process alone held 1.03 GB RSS per kicad-cli call
  # (measured 2026-11-24). Extracted it is 1.7 GB of disk and no FUSE.
  rm -rf "$d/app.new" "$d/squashfs-root" "$d/AppDir"
  # The AppImage runtime (uruntime, DwarFS) defaults to a 1 GiB block cache;
  # that alone got the extraction OOM-killed under a 1G cap (2026-11-24).
  (cd "$d" && DWARFS_CACHESIZE=256M DWARFS_WORKERS=2 \
     capped "$CAP_KICAD" "$img" --appimage-extract >/dev/null)
  # uruntime extracts into AppDir/ and leaves squashfs-root as a symlink to it
  local out="$d/squashfs-root"
  [ -L "$out" ] && out="$d/$(readlink "$out" | sed 's#^\./##')"
  mv "$out" "$d/app.new" && rm -f "$d/squashfs-root"
  rm -rf "$d/app.old"; [ -d "$d/app" ] && mv "$d/app" "$d/app.old"
  mv "$d/app.new" "$d/app" && rm -rf "$d/app.old" "$img" "$d/KiCad.AppImage"
  echo "$v" > "$d/VERSION"
  log "KiCad $v installed: $("$d/app/AppRun" kicad-cli version 2>/dev/null | tail -1)"
}

ngspice() {
  local d="$H/ngspice" v="$NGSPICE_VERSION"
  if installed "$d" "$v" && [ -x "$d/bin/ngspice" ]; then log "ngspice $v present"; return; fi
  local src="$H/cache/ngspice-$v.tar.gz" b="$H/cache/ngspice-$v-build"
  fetch "$NGSPICE_URL" "$NGSPICE_SHA256" "$src"
  rm -rf "$b" && mkdir -p "$b" && tar -xzf "$src" -C "$b" --strip-components=1
  # The CLI, not libngspice: circuitsd runs it as a capped batch process (see
  # service/src/anvil_circuits/spice.py), so a crashed run cannot take it down.
  # Configure with the FINAL prefix and stage through DESTDIR: ngspice compiles
  # its prefix into the binary (spinit) and into spinit (XSPICE code model
  # paths), so building for "$d.new" and renaming broke both (found 2026-11-24).
  (cd "$b" && capped "$CAP_NGSPICE" ./configure --prefix="$d" --enable-xspice --enable-cider \
      --enable-openmp --disable-debug --without-x >"$b/configure.log" 2>&1 \
   && capped "$CAP_NGSPICE" make -j2 >"$b/build.log" 2>&1 \
   && make install DESTDIR="$b/stage" >>"$b/build.log" 2>&1) \
    || { log "ngspice build failed; see $b/*.log"; return 1; }
  rm -rf "$d.old"; [ -d "$d" ] && mv "$d" "$d.old"
  mv "$b/stage$d" "$d" && rm -rf "$d.old" "$b"
  echo "$v" > "$d/VERSION"
  log "ngspice $v installed"
}

arduino() {
  local d="$H/arduino" v="$ARDUINO_CLI_VERSION+$ARDUINO_AVR_CORE"
  if installed "$d" "$v" && [ -x "$d/bin/arduino-cli" ]; then log "arduino-cli $v present"; return; fi
  mkdir -p "$d/bin"
  fetch "$ARDUINO_CLI_URL" "$ARDUINO_CLI_SHA256" "$H/cache/arduino-cli-$ARDUINO_CLI_VERSION.tgz"
  tar -xzf "$H/cache/arduino-cli-$ARDUINO_CLI_VERSION.tgz" -C "$d/bin" arduino-cli
  export ARDUINO_DIRECTORIES_DATA="$d/data" ARDUINO_DIRECTORIES_DOWNLOADS="$H/cache/arduino" \
         ARDUINO_DIRECTORIES_USER="$d/user"
  "$d/bin/arduino-cli" core update-index >/dev/null
  "$d/bin/arduino-cli" core install "$ARDUINO_AVR_CORE" >/dev/null
  echo "$v" > "$d/VERSION"
  log "arduino-cli $ARDUINO_CLI_VERSION with $ARDUINO_AVR_CORE installed"
}

esp32() {
  # Version = QEMU commit + hash of our host.c, so a host change relinks.
  local d="$H/esp32" hosth
  hosth=$(sha256sum "$repo/backends/esp32/host.c" | cut -c1-12)
  local v="$ESP32_QEMU_COMMIT+host-$hosth"
  if installed "$d" "$v" && [ -x "$d/esp32-host" ]; then log "esp32-host present"; return; fi
  local s="$H/cache/qemu-lcgamboa"
  # The QEMU build tree is kept in the cache: when only host.c changed, relinking
  # takes seconds instead of the full ~15 min build.
  if [ ! -f "$s/build/qemu-system-xtensa.rsp" ] || [ "$(git -C "$s" rev-parse HEAD 2>/dev/null)" != "$ESP32_QEMU_COMMIT" ]; then
    if ! tty_yes "Build the ESP32 emulator (QEMU fork, ~15 min, ~750 MB RAM, needs gcc, glib2, pixman, libgcrypt, libslirp)?" n \
       && [ -z "${ANVIL_CIRCUITS_BUILD_ESP32:-}" ]; then
      log "skipped ESP32 emulator build (rerun with ANVIL_CIRCUITS_BUILD_ESP32=1 scripts/tools.sh install esp32)"; return
    fi
    [ -d "$s/.git" ] || git clone -q -b picsimlab-esp32 "$ESP32_QEMU_REPO" "$s"
    git -C "$s" fetch -q origin "$ESP32_QEMU_COMMIT" 2>/dev/null || true
    git -C "$s" checkout -q "$ESP32_QEMU_COMMIT"
    uv venv -q "$H/cache/buildvenv" 2>/dev/null || true
    uv pip install -q -p "$H/cache/buildvenv" ninja meson
    (cd "$s" && PATH="$H/cache/buildvenv/bin:$PATH" ./configure --target-list=xtensa-softmmu \
       --disable-werror --enable-gcrypt --enable-slirp --disable-docs --disable-gtk --disable-sdl \
       --disable-opengl --disable-vnc --disable-alsa --disable-pa --disable-pipewire --disable-jack \
       --disable-oss --disable-sndio >"$s/ac-configure.log" 2>&1 \
     && PATH="$H/cache/buildvenv/bin:$PATH" capped "$CAP_ESP32" make -j2 >"$s/ac-build.log" 2>&1) \
      || { log "QEMU build failed; see $s/ac-*.log"; return 1; }
    (cd "$s/build" && rm -f qemu-system-xtensa \
     && PATH="$H/cache/buildvenv/bin:$PATH" ninja -d keeprsp qemu-system-xtensa >/dev/null)
  fi
  (cd "$s/build" && cc -O2 -c -fPIE -o ac-host.o "$repo/backends/esp32/host.c" \
   && sed -e 's#qemu-system-xtensa.p/system_main.c.o#ac-host.o#' \
          -e 's#-o qemu-system-xtensa #-o esp32-host #' qemu-system-xtensa.rsp > ac-host.rsp \
   && cc -m64 @ac-host.rsp -lpthread && strip esp32-host) || { log "esp32-host link failed"; return 1; }
  mkdir -p "$d/pc-bios"
  cp "$s/build/esp32-host" "$d/" && cp "$s"/pc-bios/esp32-v3-rom*.bin "$d/pc-bios/"
  echo "$v" > "$d/VERSION"
  log "esp32-host built (QEMU ${ESP32_QEMU_COMMIT:0:7}, host $hosth)"
}

firmware() {  # stock firmware images the emulated boards boot (MicroPython for the Pico and ESP32)
  local d="$H/firmware" v="micropython-$MICROPYTHON_PICO_VERSION-pico+esp32"
  if installed "$d" "$v"; then log "MicroPython $MICROPYTHON_PICO_VERSION (Pico, ESP32) present"; return; fi
  mkdir -p "$d"
  fetch "$MICROPYTHON_PICO_URL" "$MICROPYTHON_PICO_SHA256" "$d/micropython-rpi-pico-$MICROPYTHON_PICO_VERSION.uf2"
  fetch "$MICROPYTHON_ESP32_URL" "$MICROPYTHON_ESP32_SHA256" "$d/micropython-esp32-$MICROPYTHON_PICO_VERSION.bin"
  echo "$v" > "$d/VERSION"
  log "MicroPython $MICROPYTHON_PICO_VERSION for the Pico and the ESP32 installed"
}

status() {
  for c in kicad ngspice arduino firmware esp32; do
    printf '%-8s %s\n' "$c" "$(cat "$H/$c/VERSION" 2>/dev/null || echo 'not installed')"
  done
  printf 'home     %s\n' "$H"
}

remove() {
  if [ -d "$H" ] && tty_yes "Delete the tool directory $H (KiCad, ngspice, toolchains, caches; no user projects)?" n; then
    rm -rf -- "$H"; log "deleted $H"
  else
    log "kept $H"
  fi
}

cmd=${1:-status}; shift || true
case $cmd in
  install|update)
    if [ $# -gt 0 ]; then for c in "$@"; do "$c"; done
    else kicad; ngspice; arduino; firmware; esp32; fi ;;
  status) status ;;
  remove) remove ;;
  *) echo "usage: $0 install|update [component...] | status | remove" >&2; exit 2 ;;
esac
