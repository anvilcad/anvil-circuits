/* Run an Uno firmware in simavr for N simulated seconds, log PB5 edges and
 * UART bytes. This is the shape a "part" takes: an IRQ callback on a pin. */
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include "sim_avr.h"
#include "sim_elf.h"
#include "avr_ioport.h"
#include "avr_uart.h"

static avr_t *avr;
static int edges;
static void pin_cb(avr_irq_t *irq, uint32_t v, void *p) {
    if (edges < 6) printf("PB5=%u at t=%.6f s\n", v, avr->cycle / (double)avr->frequency);
    edges++;
}
static char line[128]; static int ll;
static void uart_cb(avr_irq_t *irq, uint32_t v, void *p) {
    if (v == '\n' || ll == 127) { line[ll] = 0; if (edges < 6) printf("uart: %s\n", line); ll = 0; }
    else if (v != '\r') line[ll++] = v;
}
int main(int argc, char **argv) {
    elf_firmware_t fw = {0};
    if (elf_read_firmware(argv[1], &fw)) return 2;
    double secs = argc > 2 ? atof(argv[2]) : 3.0;
    avr = avr_make_mcu_by_name("atmega328p");
    avr_init(avr); avr_load_firmware(avr, &fw);
    avr->frequency = 16000000;
    avr_irq_register_notify(avr_io_getirq(avr, AVR_IOCTL_IOPORT_GETIRQ('B'), 5), pin_cb, NULL);
    avr_irq_register_notify(avr_io_getirq(avr, AVR_IOCTL_UART_GETIRQ('0'), UART_IRQ_OUTPUT), uart_cb, NULL);
    uint32_t f = 0; avr_ioctl(avr, AVR_IOCTL_UART_GET_FLAGS('0'), &f);
    f &= ~AVR_UART_FLAG_STDIO; avr_ioctl(avr, AVR_IOCTL_UART_SET_FLAGS('0'), &f);
    struct timespec a, b; clock_gettime(CLOCK_MONOTONIC, &a);
    avr_cycle_count_t end = (avr_cycle_count_t)(secs * avr->frequency);
    int st = cpu_Running;
    while (avr->cycle < end && st != cpu_Done && st != cpu_Crashed) st = avr_run(avr);
    clock_gettime(CLOCK_MONOTONIC, &b);
    double wall = (b.tv_sec - a.tv_sec) + (b.tv_nsec - a.tv_nsec) / 1e9;
    printf("edges=%d over %.2f sim-s, wall %.3f s, realtime x%.1f\n", edges, secs, wall, secs / wall);
    return 0;
}
