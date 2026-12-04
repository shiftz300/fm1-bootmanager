/* SPDX-License-Identifier: GPL-3.0-only */
#include "fm1_input.h"
#include "fm1_sys.h"

/* HOME is column 7 on PA5. EDIT is column 9 on PA6. Drive each LED only
 * while its own column is selected, with a duty cycle similar to the menu. */
static void init_boot_keys(void) {
    const uint32_t rows = (1u << 5) | (1u << 6);
    const uint32_t leds = (1u << 9) | (1u << 10);
    /* PA2 must be driven low for the key matrix and its LEDs to work
     * before the guest initializes the LCD backlight. */
    const uint32_t outputs = (1u << 1) | (1u << 2) | (1u << 3) | (1u << 4);
    FM1_PR(FM1_PA, FM1_DIE) |= rows | outputs | leds;
    FM1_PR(FM1_PA, FM1_DIR) |= rows;
    FM1_PR(FM1_PA, FM1_PD) &= ~(rows | outputs);
    FM1_PR(FM1_PA, FM1_PU) &= ~outputs;
    FM1_PR(FM1_PA, FM1_PU) |= rows;
    FM1_PR(FM1_PA, FM1_OUT) &= ~(outputs | leds);
    FM1_PR(FM1_PA, FM1_DIR) &= ~(outputs | leds);
    FM1_PR(FM1_PA, FM1_HD0) |= leds;
    FM1_PR(FM1_PA, FM1_HD) |= leds;
    fm1__sr_word(0xffffu);
}

static int want_kura(void) {
    fm1_p33_timeouts = 0;
    fm1_time_init();
    init_boot_keys();
    uint32_t start = fm1_ticks();
    unsigned held = 0, released = 0;
    int selected = 0;
    do {
        unsigned down = 0;
        for (unsigned col = 7; col <= 9; col += 2) {
            unsigned row = col == 7 ? 2u : 4u;
            fm1__sr_word(0xffffu ^ (1u << col));
            fm1__wait(FM1_SETTLE_US);
            down += !!(fm1__rows() & row);
            if (!selected)
                FM1_PR(FM1_PA, FM1_OUT) |= row << 8;
            fm1__wait(80);
            FM1_PR(FM1_PA, FM1_OUT) &= ~(row << 8);
        }
        fm1__sr_word(0xffffu);
        fm1__wait(720);
        fm1_wdt_feed();
        held = down == 2 ? held + 1 : 0;
        released = down == 0 ? released + 1 : 0;
        if (fm1_ticks() - start >= 150000u * FM1_TICKS_PER_US) {
            if (!selected && held < 8)
                return 0;
            selected = 1;
        }
    } while (!selected || released < 8);
    return 1;
}
