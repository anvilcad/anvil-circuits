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
# progress LABEL TOTAL UNIT PID MEASURE...: report a background step until PID exits.
# On a terminal: one line redrawn every second (percent, rate, ETA). Without one
# (ownbox --yes, agents, logs): a plain line every 10 s, so logs stay readable.
progress() {
  local label=$1 total=$2 unit=$3 pid=$4; shift 4
  local t0 now cur rate eta pct shown el last=0 every=10 tty=
  [ -t 2 ] && tty=1 && every=1
  t0=$(date +%s)
  # without a terminal, the first line waits one interval: a rate measured over the
  # first second gave silly ETAs (1087 s for a 60 s download)
  [ -z "$tty" ] && last=$t0
  while kill -0 "$pid" 2>/dev/null; do
    sleep 1
    now=$(date +%s)
    [ $((now - last)) -ge "$every" ] || continue
    last=$now
    cur=$("$@" 2>/dev/null || echo 0)
    [ -n "$cur" ] || cur=0
    el=$((now - t0)); [ "$el" -gt 0 ] || el=1
    if [ "$unit" = s ]; then
      # no measurable total: elapsed time against the duration measured on a reference run
      if [ "$cur" -lt "$total" ]; then eta="~$((total - cur))s"; else eta="longer than usual"; fi
      if [ -n "$tty" ]; then
        printf '\r  %s: %ss elapsed, typically %ss, ETA %s   ' "$label" "$cur" "$total" "$eta" >&2
      else
        printf '  %s: %ss elapsed, typically %ss, ETA %s\n' "$label" "$cur" "$total" "$eta" >&2
      fi
      continue
    fi
    if [ "$total" -gt 0 ] 2>/dev/null; then
      pct=$((cur * 100 / total)); [ "$pct" -le 100 ] || pct=100
      rate=$((cur / el))
      if [ "$rate" -gt 0 ] && [ "$cur" -lt "$total" ]; then eta="$(( (total - cur) / rate ))s"; else eta="-"; fi
    else
      pct="?"; rate=$((cur / el)); eta="?"
    fi
    if [ "$unit" = B ]; then
      shown="$((cur / 1048576))/$((total / 1048576)) MB, $(awk "BEGIN{printf \"%.1f\", $rate/1048576}") MB/s"
    else
      shown="$cur/$total $unit, $rate $unit/s"
    fi
    if [ -n "$tty" ]; then
      printf '\r  %s: %s%% (%s), ETA %s   ' "$label" "$pct" "$shown" "$eta" >&2
    else
      printf '  %s: %s%% (%s), ETA %s, %ss elapsed\n' "$label" "$pct" "$shown" "$eta" "$el" >&2
    fi
  done
  [ -n "$tty" ] && printf '\n' >&2
  wait "$pid"
}

# timed LABEL TYPICAL_S CMD...: run CMD, showing elapsed time against a measured typical
# duration (for steps with no measurable total: configure, package installs).
# Bogdan, 2026-11-24: progress "should be everywhere where there is a wait".
timed() {
  local label=$1 typ=$2 t0; shift 2
  t0=$(date +%s)
  "$@" &
  progress "$label" "$typ" s $! sh -c "echo \$(( \$(date +%s) - $t0 ))"
}

fetch() {  # fetch URL SHA256 OUT, with progress, speed and ETA
  local url=$1 sum=$2 out=$3 total
  if [ -f "$out" ] && echo "$sum  $out" | sha256sum -c --quiet 2>/dev/null; then return 0; fi
  total=$(curl -fsSIL "$url" | tr -d '\r' | awk 'tolower($1)=="content-length:"{n=$2} END{print n+0}')
  if [ "$total" -ge 1048576 ]; then log "downloading $(basename "$out") ($((total / 1048576)) MB)"
  else log "downloading $(basename "$out") ($((total / 1024)) KB)"; fi
  rm -f "$out.part"
  curl -fsSL --retry 3 -o "$out.part" "$url" &
  progress "download" "$total" B $! stat -c %s "$out.part" \
    || { rm -f "$out.part"; log "download failed: $url"; return 1; }
  if [ "$sum" != "-" ]; then
    echo "$sum  $out.part" | sha256sum -c --quiet || { rm -f "$out.part"; log "checksum mismatch: $url"; return 1; }
  fi
  mv "$out.part" "$out"
}

installed() { [ -f "$1/VERSION" ] && [ "$(cat "$1/VERSION")" = "$2" ]; }

version_ge() {  # version_ge A B: A >= B, dotted numbers
  [ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -1)" = "$2" ]
}

# probe_kicad CMD...: the version if CMD is a kicad-cli at least KICAD_MIN_VERSION that
# can also export a netlist from our probe schematic (catches a Flatpak whose sandbox
# cannot see our files, or a broken install), else nothing. The probe is written in
# KiCad 9's format with a KiCad 9 library symbol, so every accepted version reads it
# (the showcase schematic embeds KiCad 10 symbols, which KiCad 9 cannot parse).
probe_kicad() {
  local v tmp
  v=$("$@" version 2>/dev/null | tail -1 | grep -oE '^[0-9]+(\.[0-9]+)+') || return 1
  version_ge "$v" "$KICAD_MIN_VERSION" || { log "KiCad $v at $* is older than $KICAD_MIN_VERSION (oldest tested)"; return 1; }
  tmp=$(mktemp -d "$H/cache/kprobe.XXXX")
  cp "$repo/service/src/anvil_circuits/data/probe/probe.kicad_sch" \
     "$repo/service/src/anvil_circuits/data/probe/probe.kicad_pro" "$tmp/"
  if "$@" sch export netlist --format kicadsexpr -o "$tmp/n.net" "$tmp/probe.kicad_sch" >/dev/null 2>&1 \
     && grep -q '"/MID"' "$tmp/n.net"; then
    rm -rf "$tmp"; echo "$v"; return 0
  fi
  rm -rf "$tmp"; log "KiCad $v at $* failed the netlist probe"; return 1
}

write_choice() {  # write_choice DIR KIND VERSION CMD...: what the service runs (DIR/cli.json)
  local d=$1 kind=$2 v=$3; shift 3
  mkdir -p "$d"
  python3 - "$d/cli.json" "$kind" "$v" "$@" <<'PY'
import json, sys
json.dump({"kind": sys.argv[2], "version": sys.argv[3], "cmd": sys.argv[4:]}, open(sys.argv[1], "w"))
PY
}

kicad() {
  local d="$H/kicad" v="$KICAD_VERSION" sv exe
  mkdir -p "$d"
  # 1. a KiCad already on the system wins (Bogdan, 2026-11-24): kicad-cli on PATH
  #    (Arch's kicad package), then a Flatpak org.kicad.KiCad. Set
  #    ANVIL_CIRCUITS_BUNDLED_KICAD=1 to skip both.
  if [ -z "${ANVIL_CIRCUITS_BUNDLED_KICAD:-}" ]; then
    if exe=$(type -P kicad-cli) && sv=$(probe_kicad "$exe"); then
      write_choice "$d" system "$sv" "$exe"
      log "KiCad: system $sv at $exe (bundled not needed)"
      return
    fi
    if command -v flatpak >/dev/null && flatpak info org.kicad.KiCad >/dev/null 2>&1 \
       && sv=$(probe_kicad flatpak run --command=kicad-cli org.kicad.KiCad); then
      write_choice "$d" flatpak "$sv" flatpak run --command=kicad-cli org.kicad.KiCad
      log "KiCad: Flatpak org.kicad.KiCad $sv (bundled not needed)"
      return
    fi
    log "no usable system KiCad (need kicad-cli >= $KICAD_MIN_VERSION); using the bundled $v"
  fi
  # 2. bundled: the official AppImage, extracted
  if installed "$d" "$v" && [ -x "$d/app/AppRun" ]; then
    write_choice "$d" bundled "$v" "$d/app/AppRun" kicad-cli
    log "KiCad: bundled $v present"; return
  fi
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
  log "extracting KiCad $v (${KICAD_EXTRACT_ENTRIES} files, $((KICAD_EXTRACT_BYTES / 1048576)) MB)"
  # The AppImage runtime (uruntime, DwarFS) defaults to a 1 GiB block cache;
  # that alone got the extraction OOM-killed under a 1G cap (2026-11-24).
  (cd "$d" && DWARFS_CACHESIZE=256M DWARFS_WORKERS=2 \
     capped "$CAP_KICAD" "$img" --appimage-extract >/dev/null) &
  progress "extract" "$KICAD_EXTRACT_ENTRIES" files $! \
    sh -c "find '$d/AppDir' '$d/squashfs-root' 2>/dev/null | wc -l" \
    || { log "KiCad extraction failed"; return 1; }
  # uruntime extracts into AppDir/ and leaves squashfs-root as a symlink to it
  local out="$d/squashfs-root"
  [ -L "$out" ] && out="$d/$(readlink "$out" | sed 's#^\./##')"
  mv "$out" "$d/app.new" && rm -f "$d/squashfs-root"
  rm -rf "$d/app.old"; [ -d "$d/app" ] && mv "$d/app" "$d/app.old"
  mv "$d/app.new" "$d/app" && rm -rf "$d/app.old" "$img" "$d/KiCad.AppImage"
  echo "$v" > "$d/VERSION"
  write_choice "$d" bundled "$v" "$d/app/AppRun" kicad-cli
  log "KiCad: bundled $v installed: $("$d/app/AppRun" kicad-cli version 2>/dev/null | tail -1)"
}

# probe_ngspice EXE: its version if it is at least NGSPICE_MIN_VERSION and runs an
# XSPICE gain block (the code models are what a broken or partial install loses)
probe_ngspice() {
  local v tmp out
  # stdin from /dev/null: ngspice is interactive by default and otherwise waits on it
  v=$("$1" --version </dev/null 2>/dev/null | grep -oE 'ngspice-[0-9]+' | head -1 | cut -d- -f2) || return 1
  [ -n "$v" ] && [ "$v" -ge "$NGSPICE_MIN_VERSION" ] 2>/dev/null \
    || { log "ngspice ${v:-?} at $1 is older than $NGSPICE_MIN_VERSION (oldest tested)"; return 1; }
  tmp=$(mktemp -d "$H/cache/nprobe.XXXX")
  printf '* probe\nV1 a 0 1\nR1 a 0 1k\nA1 a b amp\n.model amp gain(gain=2)\nR2 b 0 1k\n.control\nop\nprint v(b)\n.endc\n.end\n' > "$tmp/p.cir"
  out=$(timeout 60 "$1" -b "$tmp/p.cir" </dev/null 2>&1); rm -rf "$tmp"
  echo "$out" | grep -qE 'v\(b\) = 2\.0' || { log "ngspice $v at $1 failed the XSPICE probe"; return 1; }
  echo "$v"
}

ngspice() {
  local d="$H/ngspice" v="$NGSPICE_VERSION" sv exe
  mkdir -p "$d"
  # A system ngspice of a tested version skips the ~8 min build (extension of
  # Bogdan's "use the system KiCad" rule, by the manager, 2026-11-24).
  # type -P, not command -v: inside this script "ngspice" is also the name of this
  # function, and command -v returned the function, so the probe recursed forever.
  if [ -z "${ANVIL_CIRCUITS_BUNDLED_NGSPICE:-}" ] && exe=$(type -P ngspice) && sv=$(probe_ngspice "$exe"); then
    write_choice "$d" system "$sv" "$exe"
    log "ngspice: system $sv at $exe (no build needed)"
    return
  fi
  if installed "$d" "$v" && [ -x "$d/bin/ngspice" ]; then
    write_choice "$d" bundled "$v" "$d/bin/ngspice"
    log "ngspice: bundled $v present"; return
  fi
  local src="$H/cache/ngspice-$v.tar.gz" b="$H/cache/ngspice-$v-build" nsrc
  fetch "$NGSPICE_URL" "$NGSPICE_SHA256" "$src"
  rm -rf "$b" && mkdir -p "$b" && tar -xzf "$src" -C "$b" --strip-components=1
  nsrc=$NGSPICE_BUILD_OBJECTS
  log "building ngspice $v from source ($nsrc objects; 3-8 min at -j2 depending on load)"
  # The CLI, not libngspice: circuitsd runs it as a capped batch process (see
  # service/src/anvil_circuits/spice.py), so a crashed run cannot take it down.
  # Configure with the FINAL prefix and stage through DESTDIR: ngspice compiles
  # its prefix into the binary (spinit) and into spinit (XSPICE code model
  # paths), so building for "$d.new" and renaming broke both (found 2026-11-24).
  (cd "$b" && capped "$CAP_NGSPICE" ./configure --prefix="$d" --enable-xspice --enable-cider \
      --enable-openmp --disable-debug --without-x >"$b/configure.log" 2>&1 \
   && capped "$CAP_NGSPICE" make -j2 >"$b/build.log" 2>&1 \
   && make install DESTDIR="$b/stage" >>"$b/build.log" 2>&1) &
  # progress: compiled objects against the count measured on a full build of 47
  progress "compile" "$nsrc" files $! sh -c "find '$b/src' -name '*.o' | wc -l" \
    || { log "ngspice build failed; see $b/*.log"; return 1; }
  rm -rf "$d.old"; [ -d "$d/bin" ] && mv "$d" "$d.old" && mkdir -p "$d"
  cp -a "$b/stage$d/." "$d/" && rm -rf "$d.old" "$b"
  echo "$v" > "$d/VERSION"
  write_choice "$d" bundled "$v" "$d/bin/ngspice"
  log "ngspice: bundled $v installed"
}

arduino() {
  local d="$H/arduino" v="$ARDUINO_CLI_VERSION+$ARDUINO_AVR_CORE"
  if installed "$d" "$v" && [ -x "$d/bin/arduino-cli" ]; then log "arduino-cli $v present"; return; fi
  mkdir -p "$d/bin"
  fetch "$ARDUINO_CLI_URL" "$ARDUINO_CLI_SHA256" "$H/cache/arduino-cli-$ARDUINO_CLI_VERSION.tgz"
  tar -xzf "$H/cache/arduino-cli-$ARDUINO_CLI_VERSION.tgz" -C "$d/bin" arduino-cli
  export ARDUINO_DIRECTORIES_DATA="$d/data" ARDUINO_DIRECTORIES_DOWNLOADS="$H/cache/arduino" \
         ARDUINO_DIRECTORIES_USER="$d/user"
  log "installing the Arduino AVR core (compiler and libraries, ~140 MB download)"
  timed "arduino core" "$TYPICAL_ARDUINO_CORE_S" sh -c \
    "'$d/bin/arduino-cli' core update-index >/dev/null && '$d/bin/arduino-cli' core install '$ARDUINO_AVR_CORE' >/dev/null" \
    || { log "arduino core install failed"; return 1; }
  echo "$v" > "$d/VERSION"
  log "arduino-cli $ARDUINO_CLI_VERSION with $ARDUINO_AVR_CORE installed"
}

pico_arduino() {  # earlephilhower's arduino-pico core, so Arduino sketches build for the Pico
  local d="$H/arduino" v="$ARDUINO_RP2040_CORE" free
  if [ -f "$d/rp2040.VERSION" ] && [ "$(cat "$d/rp2040.VERSION")" = "$v" ]; then
    log "Arduino core for the Pico ($v) present"; return; fi
  [ -x "$d/bin/arduino-cli" ] || arduino
  free=$(df -Pk "$H/" | awk 'NR==2 {print int($4/1048576)}')
  if [ -t 0 ]; then
    tty_yes "Install the Arduino core for the Pico (lets Arduino sketches run on the Pico; ~450 MB download, ~1.9 GB on disk, ${free} GB free)?" y \
      || { log "skipped the Pico Arduino core (later: scripts/tools.sh install pico_arduino)"; return; }
  elif [ "$free" -lt 3 ]; then
    log "skipped the Pico Arduino core: needs ~1.9 GB, ${free} GB free under $H (later: scripts/tools.sh install pico_arduino)"; return
  fi
  export ARDUINO_DIRECTORIES_DATA="$d/data" ARDUINO_DIRECTORIES_DOWNLOADS="$H/cache/arduino" \
         ARDUINO_DIRECTORIES_USER="$d/user"
  log "installing the Arduino core for the Pico ($v: core, ARM and RISC-V compilers, ~450 MB download)"
  timed "pico core" "$TYPICAL_PICO_CORE_S" sh -c \
    "'$d/bin/arduino-cli' core update-index --additional-urls '$ARDUINO_RP2040_INDEX' >/dev/null && '$d/bin/arduino-cli' core install '$v' --additional-urls '$ARDUINO_RP2040_INDEX' >/dev/null" \
    || { log "Pico Arduino core install failed"; return 1; }
  echo "$v" > "$d/rp2040.VERSION"
  log "Arduino core for the Pico ($v) installed"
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
    if [ ! -d "$s/.git" ]; then
      log "cloning the ESP32 QEMU fork (about 200 MB)"
      if [ -t 2 ]; then
        git clone --progress -b picsimlab-esp32 "$ESP32_QEMU_REPO" "$s"   # git's own meter
      else
        timed "clone" "$TYPICAL_QEMU_CLONE_S" git clone -q -b picsimlab-esp32 "$ESP32_QEMU_REPO" "$s"
      fi || { log "clone failed"; return 1; }
    fi
    # a cache cloned before the switch to SSH still has its HTTPS remote: rewrite it
    git -C "$s" remote set-url origin "$ESP32_QEMU_REPO"
    git -C "$s" fetch -q origin "$ESP32_QEMU_COMMIT" 2>/dev/null || true
    git -C "$s" checkout -q "$ESP32_QEMU_COMMIT"
    log "build tools (meson, ninja) for the QEMU build"
    timed "build tools" "$TYPICAL_BUILDVENV_S" sh -c \
      "uv venv -q '$H/cache/buildvenv' 2>/dev/null; uv pip install -q -p '$H/cache/buildvenv' ninja meson" \
      || { log "could not install meson/ninja"; return 1; }
    log "configuring QEMU"
    timed "configure" "$TYPICAL_QEMU_CONFIGURE_S" sh -c "cd '$s' && PATH='$H/cache/buildvenv/bin':\$PATH ./configure \
       --target-list=xtensa-softmmu --disable-werror --enable-gcrypt --enable-slirp --disable-docs \
       --disable-gtk --disable-sdl --disable-opengl --disable-vnc --disable-alsa --disable-pa \
       --disable-pipewire --disable-jack --disable-oss --disable-sndio >'$s/ac-configure.log' 2>&1" \
      || { log "QEMU configure failed; see $s/ac-configure.log"; return 1; }
    log "compiling QEMU for the ESP32 ($QEMU_BUILD_STEPS steps, -j2)"
    : > "$s/ac-build.log"
    (cd "$s" && PATH="$H/cache/buildvenv/bin:$PATH" capped "$CAP_ESP32" make -j2 >"$s/ac-build.log" 2>&1) &
    # ninja prints [n/N] per finished step; count against the total measured for this config
    progress "compile" "$QEMU_BUILD_STEPS" steps $! \
      sh -c "grep -o '\[[0-9]*/' '$s/ac-build.log' | tail -1 | tr -d '[/'" \
      || { log "QEMU build failed; see $s/ac-build.log"; return 1; }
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
  local c
  for c in kicad ngspice; do  # these two may be the system's: cli.json says which
    if [ -f "$H/$c/cli.json" ]; then
      printf '%-8s %s\n' "$c" "$(python3 -c 'import json,sys; c=json.load(open(sys.argv[1])); print(c["kind"], c["version"], " ".join(c["cmd"]))' "$H/$c/cli.json")"
    else
      printf '%-8s %s\n' "$c" "$(cat "$H/$c/VERSION" 2>/dev/null || echo 'not installed')"
    fi
  done
  for c in arduino firmware esp32; do
    printf '%-8s %s\n' "$c" "$(cat "$H/$c/VERSION" 2>/dev/null || echo 'not installed')"
  done
  printf '%-8s %s\n' "pico-ard" "$(cat "$H/arduino/rp2040.VERSION" 2>/dev/null || echo 'not installed')"
  printf 'home     %s\n' "$H"
}

remove() {
  if [ -d "$H" ] && tty_yes "Delete the tool directory $H (KiCad, ngspice, toolchains, caches; no user projects)?" n; then
    rm -rf -- "$H"; log "deleted $H"
  else
    log "kept $H"
  fi
}

# Guard: edits to this file have twice deleted a step function by accident
# (firmware, then kicad); fail loudly before doing anything if one is missing.
for f in kicad ngspice arduino pico_arduino firmware esp32 probe_kicad probe_ngspice write_choice progress fetch \
         installed version_ge capped log tty_yes status remove; do
  declare -F "$f" >/dev/null || { echo "tools.sh: internal error: function $f is missing" >&2; exit 70; }
done

cmd=${1:-status}; shift || true
case $cmd in
  install|update)
    if [ $# -gt 0 ]; then for c in "$@"; do "$c"; done
    else kicad; ngspice; arduino; pico_arduino; firmware; esp32; fi ;;
  status) status ;;
  remove) remove ;;
  *) echo "usage: $0 install|update [component...] | status | remove" >&2; exit 2 ;;
esac
