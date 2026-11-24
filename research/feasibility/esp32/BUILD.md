# esp32-host build recipe (pinned)

Source: https://github.com/lcgamboa/qemu, branch `picsimlab-esp32`, commit
`fac9a4689ba3e0aff149e2788dfdcba7ef6c7d3d` (2026-11-22). GPL-2.0.

Needs: gcc, make, ninja and meson (a venv is enough), glib2, pixman, libgcrypt,
libslirp. Measured: 920 s at -j2, peak 736 MiB.

```sh
git clone -b picsimlab-esp32 https://github.com/lcgamboa/qemu && cd qemu
git checkout fac9a4689ba3e0aff149e2788dfdcba7ef6c7d3d
./configure --target-list=xtensa-softmmu --disable-werror --enable-gcrypt --enable-slirp \
  --disable-docs --disable-gtk --disable-sdl --disable-opengl --disable-vnc \
  --disable-alsa --disable-pa --disable-pipewire --disable-jack --disable-oss --disable-sndio
make -j2
cd build
# Re-link qemu-system-xtensa with our host instead of system/main.c.
# QEMU objects are -fPIE; a shared libqemu would need a separate -fPIC build.
mv qemu-system-xtensa qemu-system-xtensa.bin
ninja -d keeprsp qemu-system-xtensa
cc -O2 -c -fPIE -o host.o /path/to/esp32_host.c
sed -e 's#qemu-system-xtensa.p/system_main.c.o#host.o#' \
    -e 's#-o qemu-system-xtensa #-o esp32-host #' qemu-system-xtensa.rsp > host.rsp
cc -m64 @host.rsp
```

Run: `esp32-host TIMEOUT_S -nographic -machine esp32-picsimlab -m 4M -L build/pc-bios
-drive file=flash.bin,if=mtd,format=raw -serial mon:stdio`, where `flash.bin` is a
4 MiB image with the app at 0x1000.
