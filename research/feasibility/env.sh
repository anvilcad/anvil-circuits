# Source this to rerun the feasibility probes against the trimmed tool home.
# The original research install (/mnt/anvil/ac-tools, extracted Arch KiCad,
# Renode, Espressif QEMU, sources) was deleted on 2026-11-24 after Phase 1;
# what remains is what the service itself uses.
export ANVIL_CIRCUITS_HOME=${ANVIL_CIRCUITS_HOME:-/mnt/anvil/ac-home}
H=$ANVIL_CIRCUITS_HOME
export PATH=$H/ngspice/usr/bin:$H/bin:$PATH
export LD_LIBRARY_PATH=$H/ngspice/usr/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}
export ARDUINO_DIRECTORIES_DATA=$H/arduino15
export ARDUINO_DIRECTORIES_DOWNLOADS=$H/arduino15/staging
export ARDUINO_DIRECTORIES_USER=$H/arduino-user
kicad-cli() { "$H/kicad/KiCad.AppImage" kicad-cli "$@"; }
