/* SPDX-License-Identifier: GPL-3.0-only
 * Read-only network stage. It owns low SRAM until it hands off at 0x01c30000.
 * Pairing comes from the individually generated image outside the compressed stream. */
#include <stdint.h>
#include "fm1_time.h"
#include "fm1_power.h"
#include "fm1_sys.h"
#include "fm1_ble.h"
#include "fm1_flash.h"
#include "ble_vm.h"
#include "string.h"
#include "kura_net.h"
#include "object_io.h"
#include "kura_auth.h"
#include "stage_config.h"

static void fm1_fault(const fm1_crash_t *c) {
    (void)c;
    fm1_reboot();
}
static kura_object_client client;
static uint32_t dma[1024] __attribute__((section(".nb_dma"), aligned(4)));
void kura_packet(const uint8_t *packet, unsigned n) { kura_object_receive(&client, packet, n); }

static int read_trim(void *unused, uint32_t offset, uint8_t *dst, uint32_t n) {
    (void)unused;
    /* Keep each SPI read short while XIP is suspended. */
    while (n) {
        unsigned bytes = n > 256 ? 256 : n;
        if (FL_FAR(fl_read_ram)(offset, dst, bytes))
            return -1;
        offset += bytes;
        dst += bytes;
        n -= bytes;
    }
    return 0;
}

static uint32_t poll_ms;

static int wait_read(void) {
    uint32_t last = fm1_ticks(), remainder = 0, ms = 0;
    while (client.result == KURA_OBJECT_PENDING) {
        fm1_wdt_feed();
        kn_poll();
        uint32_t now = fm1_ticks();
        remainder += now - last;
        last = now;
        ms += remainder / 24000u;
        remainder %= 24000u;
        kura_object_poll(&client, poll_ms + ms);
        if (ms > 60000u)
            return 0;
    }
    poll_ms += ms;
    return client.result == KURA_OBJECT_OK;
}

static int fetch(const struct stage_pair *pair) {
    struct ble_vm_info info;
    struct ble_rf_trims trims;
    if (!ble_vm_scan(read_trim, 0, &info, &trims, 0, 0)) {
#ifdef STAGE_RF_COPY
        if (!ble_rf_copy_ok(STAGE_RF_COPY)) return 0;
        ble_rf_copy_get(STAGE_RF_COPY, &trims);
#else
        return 0;
#endif
    }
    uint32_t t = fm1_ticks();
    while (fm1_ticks() - t < 3000000u * FM1_TICKS_PER_US)
        fm1_wdt_feed();
    fm1_rf_cal_mode = 2;
    fm1_ble_rf_init(trims.x106, trims.x107, trims.x108, trims.x187);
    kn_start(pair->ssid, pair->password, pair->ip, pair->port, dma, sizeof dma);
    t = fm1_ticks();
    while (kn_state() == 0 && fm1_ticks() - t < 60000000u * FM1_TICKS_PER_US) {
        fm1_wdt_feed();
        kn_poll();
    }
    if (kn_state() != 1)
        return 0;
    if (!kura_fm1_object_open(&client, pair->object_key))
        return 0;
    if (kura_object_stat(&client, STAGE_OBJECT) != KURA_OBJECT_PENDING || !wait_read() ||
        client.info.bytes != STAGE_BYTES)
        return 0;
    uint8_t *ram = (void *)0x01c30000;
    if (kura_object_read(&client, STAGE_OBJECT, client.info, 0, ram, STAGE_BYTES) !=
            KURA_OBJECT_PENDING ||
        !wait_read())
        return 0;
    uint8_t hash[32];
    kura_sha256(ram, STAGE_BYTES, hash);
    if (memcmp(hash, stage_hash, 32))
        return 0;
    memcpy(ram + STAGE_PAIR_AT, pair, sizeof *pair);
    return 1;
}

void fm1_cstart(void) {
    extern uint32_t _bss_start[], _bss_end[], _pool_start[], _pool_end[], _rt_start[], _rt_end[],
        _rt_load[];
    extern uint32_t _data_start[], _data_end[], _data_load[];
    const struct stage_pair *pair = (void *)(uintptr_t)fm1_boot_param();
    fm1_time_init();
    memcpy(_rt_start, _rt_load, (uintptr_t)_rt_end - (uintptr_t)_rt_start);
    memcpy(_data_start, _data_load, (uintptr_t)_data_end - (uintptr_t)_data_start);
    memset(_bss_start, 0, (uintptr_t)_bss_end - (uintptr_t)_bss_start);
    memset(_pool_start, 0, (uintptr_t)_pool_end - (uintptr_t)_pool_start);
    fm1_power_init();
    fm1_wdt_arm(0x0d);
    if (fetch(pair)) {
        kn_stop();
        fm1_wdt_stop();
        __asm__ volatile("csync" ::: "memory");
        ((void (*)(uint32_t))(uintptr_t)0x01c30000u)(60);
    }
    fm1_reboot();
}
