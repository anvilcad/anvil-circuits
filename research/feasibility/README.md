# Feasibility probes (Phase 1, 2026-11-24)

The scripts behind the numbers in `docs/PLAN.md` section 6. They assume the
user-space toolchain under `/mnt/anvil/ac-tools` (see `env.sh`). That layout is
a throwaway research install, not the shipping one; the shipping install is the
ownbox manifest described in the plan.

| Probe | Run |
|---|---|
| ngspice RC filter | `source env.sh; cd ngspice; ngspice -b rc_ac.cir; ngspice -b rc_tran.cir` |
| KiCad board via pcbnew | `python3 -P board_probe.py X.kicad_pcb` (or the AppImage's `python3.11`) |
| Uno blink firmware | `arduino-cli compile -b arduino:avr:uno --output-dir firmware/blink/build firmware/blink` |
| simavr | build `simavr/blink_probe.c` against libsimavr (command in the plan log), run with the .elf |
| avr8js | `cd avr8js; npm ci; node blink_probe.mjs ../firmware/blink/build/blink.ino.hex 5` |
| ESP32 (lcgamboa QEMU) | `esp32/esp32_host.c`, see plan section 6.4 |
