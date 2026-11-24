/* esp32-host: lcgamboa's ESP32 QEMU with our board-runtime protocol.
 *
 * Linked into the QEMU executable in place of system/main.c (QEMU objects are
 * built -fPIE, not -fPIC, so a shared libqemu needs a separate -fPIC build).
 * GPL-2.0, like the QEMU it links; the MIT runtime talks to it only over pipes.
 *
 * Channels (the parent opens fds 3 and 4 before exec):
 *   stdio  UART0, via QEMU's own -serial stdio
 *   fd 3   events out, one text line each, times in QEMU virtual ns:
 *            P <gpio> <0|1> <ns>        output level changed
 *            D <gpio> <0|1>             direction (1 = output)
 *            W <addr> <byte> <ns>       I2C write to a registered device
 *            S <addr> <ns> / E <addr>   I2C start / finish
 *            U <gpio> <up> <down>       pull-up / pull-down enable changed
 *            T <ns>                     heartbeat every 10 ms of host time
 *   fd 4   commands in:
 *            S <gpio> <0|1>             drive an input pin
 *            A <channel> <0..4095>      ADC1 channel value
 *            I <addr>                   an I2C device exists at addr (ACKs it)
 *            Q                          quit
 *
 * I2C writes are ACKed here for registered addresses rather than asking the
 * runtime, so a transfer never waits on a pipe round trip; reads return 0xFF
 * (v1 parts on ESP32 are write-only: SSD1306).
 */
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

typedef struct {
    void (*write_pin)(int pin, int value);
    void (*dir_pin)(int pin, int value);
    int (*i2c_event)(const uint8_t id, const uint8_t addr, const uint16_t event);
    uint8_t (*spi_event)(const uint8_t id, const uint16_t event);
    void (*uart_tx_event)(const uint8_t id, const uint8_t value);
    const short int *pinmap;
    void (*rmt_event)(const uint8_t channel, const uint32_t config0, const uint32_t value);
} callbacks_t;

void qemu_picsimlab_register_callbacks(void *arg);
void qemu_picsimlab_set_pin(int pin, int value);
void qemu_picsimlab_set_apin(int chn, int value);
uint32_t *qemu_picsimlab_get_internals(int cfg); /* 3 = IO_MUX registers, by GPIO */
void qemu_init(int argc, char **argv);
int qemu_main_loop(void);
int64_t qemu_clock_get_ns(int type); /* QEMU_CLOCK_VIRTUAL = 1 */

#define NPINS 40
static short int pinmap[NPINS + 1];
static FILE *ev;
static pthread_mutex_t ev_lock = PTHREAD_MUTEX_INITIALIZER;
static int last[NPINS + 1];
static volatile uint8_t known[128];

static int64_t vt(void) { return qemu_clock_get_ns(1); }

static void emit(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
#include <stdarg.h>
static void emit(const char *fmt, ...) {
    va_list ap;
    pthread_mutex_lock(&ev_lock);
    va_start(ap, fmt);
    vfprintf(ev, fmt, ap);
    va_end(ap);
    fflush(ev);
    pthread_mutex_unlock(&ev_lock);
}

/* board pin index i (1-based) is GPIO i-1 */
static void write_pin(int pin, int v) {
    if (pin > 0 && pin <= NPINS && last[pin] != v) {
        last[pin] = v;
        emit("P %d %d %lld\n", pin - 1, v, (long long)vt());
    }
}
static void dir_pin(int pin, int v) {
    if (pin > 0 && pin <= NPINS) emit("D %d %d\n", pin - 1, v);
}
static int i2c_event(const uint8_t id, const uint8_t addr, const uint16_t e) {
    uint8_t a = addr & 0x7f;
    switch (e & 0xff) {
    case 0: /* START_RECV */
    case 1: /* START_SEND */
        if (!known[a]) return 1; /* NACK: nothing at this address */
        emit("S %d %lld\n", a, (long long)vt());
        return 0;
    case 3: emit("E %d\n", a); return 0;           /* FINISH */
    case 5: emit("W %d %d %lld\n", a, e >> 8, (long long)vt()); return 0; /* write */
    case 6: return 0xff;                            /* read */
    default: return 0;
    }
}
static uint8_t spi_event(const uint8_t id, const uint16_t e) { return 0; }
static void uart_tx(const uint8_t id, const uint8_t v) { }
static void rmt_event(const uint8_t c, const uint32_t a, const uint32_t b) { }

static void *commands(void *arg) {
    FILE *in = fdopen(4, "r");
    char line[128];
    if (!in) return NULL;
    while (fgets(line, sizeof line, in)) {
        int a, b;
        if (sscanf(line, "S %d %d", &a, &b) == 2 && a >= 0 && a < NPINS) qemu_picsimlab_set_pin(a + 1, b);
        else if (sscanf(line, "A %d %d", &a, &b) == 2) qemu_picsimlab_set_apin(a, b);
        else if (sscanf(line, "I %d", &a) == 1 && a >= 0 && a < 128) known[a] = 1;
        else if (line[0] == 'Q') _exit(0);
    }
    _exit(0); /* parent closed the pipe: it is gone, so are we */
}

/* The fork does not apply IO_MUX pull resistors to pin levels, so we report
 * them and the runtime models the pull (found 2026-11-24: a PULL_UP input on
 * an open button read 0). IO_MUX bits per the ESP32 TRM: FUN_WPU = 8, FUN_WPD = 7. */
static void *heartbeat(void *arg) {
    int pull[NPINS];
    for (int i = 0; i < NPINS; i++) pull[i] = -1;
    for (;;) {
        usleep(10000);
        uint32_t *mux = qemu_picsimlab_get_internals(3);
        if (mux) {
            for (int g = 0; g < NPINS; g++) {
                int p = ((mux[g] >> 8) & 1) | (((mux[g] >> 7) & 1) << 1);
                if (p != pull[g]) { pull[g] = p; emit("U %d %d %d\n", g, p & 1, p >> 1); }
            }
        }
        emit("T %lld\n", (long long)vt());
    }
    return NULL;
}

int main(int argc, char **argv) {
    ev = fdopen(3, "w");
    if (!ev) { fprintf(stderr, "esp32-host: fd 3 (events) not open\n"); return 2; }
    pinmap[0] = NPINS;
    for (int i = 1; i <= NPINS; i++) { pinmap[i] = i - 1; last[i] = -1; }
    static callbacks_t cb = { write_pin, dir_pin, i2c_event, spi_event, uart_tx, pinmap, rmt_event };
    qemu_picsimlab_register_callbacks(&cb);
    qemu_init(argc, argv);
    pthread_t t1, t2;
    pthread_create(&t1, NULL, commands, NULL);
    pthread_create(&t2, NULL, heartbeat, NULL);
    return qemu_main_loop();
}
