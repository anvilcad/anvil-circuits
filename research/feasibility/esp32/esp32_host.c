/* Feasibility host for lcgamboa's ESP32 QEMU (libqemu-xtensa.so).
 * Registers the picsimlab callbacks, maps board pins 1..40 to GPIO 0..39,
 * and logs every pin write with host time. A real esp32-host forwards these
 * events over a socket to the board runtime instead of printing them. */
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <pthread.h>
#include <unistd.h>
#include <time.h>

typedef struct {
    void (*write_pin)(int pin, int value);
    void (*dir_pin)(int pin, int value);
    int (*i2c_event)(const uint8_t id, const uint8_t addr, const uint16_t event);
    uint8_t (*spi_event)(const uint8_t id, const uint16_t event);
    void (*uart_tx_event)(const uint8_t id, const uint8_t value);
    const short int *pinmap;
    void (*rmt_event)(const uint8_t channel, const uint32_t config0, const uint32_t value);
} callbacks_t;

static short int pinmap[41];
static struct timespec t0;
static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t);
    return (t.tv_sec - t0.tv_sec) + (t.tv_nsec - t0.tv_nsec) / 1e9; }
static int last[41];
static void write_pin(int pin, int v) {
    if (pin > 0 && pin <= 40 && last[pin] != v) { last[pin] = v;
        fprintf(stderr, "PIN gpio%d=%d host_t=%.3f\n", pinmap[pin], v, now()); }
}
static void dir_pin(int pin, int v) { }
static int i2c_event(const uint8_t id, const uint8_t addr, const uint16_t ev) { return 0; }
static uint8_t spi_event(const uint8_t id, const uint16_t ev) { return 0; }
static void uart_tx(const uint8_t id, const uint8_t v) { }
static void rmt_event(const uint8_t c, const uint32_t a, const uint32_t b) { }

static void *killer(void *arg) { sleep(*(int *)arg); fprintf(stderr, "HOST timeout, exiting\n"); _exit(0); }

int main(int argc, char **argv) {
    clock_gettime(CLOCK_MONOTONIC, &t0);
    void *h = dlopen(argv[1], RTLD_NOW | RTLD_GLOBAL);
    if (!h) { fprintf(stderr, "dlopen: %s\n", dlerror()); return 2; }
    void (*reg)(void *) = dlsym(h, "qemu_picsimlab_register_callbacks");
    void (*qinit)(int, char **) = dlsym(h, "qemu_init");
    int (*qloop)(void) = dlsym(h, "qemu_main_loop");
    if (!reg || !qinit || !qloop) { fprintf(stderr, "missing symbols\n"); return 2; }
    pinmap[0] = 40; for (int i = 1; i <= 40; i++) pinmap[i] = i - 1;
    static callbacks_t cb = { write_pin, dir_pin, i2c_event, spi_event, uart_tx, pinmap, rmt_event };
    reg(&cb);
    static int secs; secs = atoi(argv[2]);
    pthread_t th; pthread_create(&th, NULL, killer, &secs);
    qinit(argc - 2, argv + 2);   /* argv[2] stands in for argv[0] */
    return qloop();
}
