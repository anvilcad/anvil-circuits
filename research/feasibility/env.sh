# Source this to use the user-space EDA toolchain on /mnt/anvil (no root install).
# KiCad 10 + ngspice 47 are Arch packages extracted into $AC_ROOT; they link
# against system libs (wxwidgets, opencascade, ...), so a system upgrade can
# break them until they are re-extracted at the matching version.
export AC_TOOLS=/mnt/anvil/ac-tools
export AC_ROOT=$AC_TOOLS/arch-root
export PATH=$AC_ROOT/usr/bin:$AC_TOOLS/bin:$PATH
export LD_LIBRARY_PATH=$AC_ROOT/usr/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}
export PYTHONPATH=$AC_ROOT/usr/lib/python3.14/site-packages${PYTHONPATH:+:$PYTHONPATH}
# KiCad resolves its library tables through these; it otherwise looks in /usr/share/kicad.
export KICAD10_SYMBOL_DIR=$AC_ROOT/usr/share/kicad/symbols
export KICAD10_FOOTPRINT_DIR=$AC_ROOT/usr/share/kicad/footprints
export KICAD10_TEMPLATE_DIR=$AC_ROOT/usr/share/kicad/template
export KICAD10_3DMODEL_DIR=$AC_ROOT/usr/share/kicad/3dmodels
# ngspice code models and spinit
export SPICE_LIB_DIR=$AC_ROOT/usr/share/ngspice
export SPICE_SCRIPTS=$AC_ROOT/usr/share/ngspice/scripts
# arduino-cli keeps cores/toolchains in ~/.arduino15 by default, which is on the full root fs.
export ARDUINO_DIRECTORIES_DATA=$AC_TOOLS/arduino15
export ARDUINO_DIRECTORIES_DOWNLOADS=$AC_TOOLS/arduino15/staging
export ARDUINO_DIRECTORIES_USER=$AC_TOOLS/arduino-user
