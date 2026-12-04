/* SPDX-License-Identifier: GPL-3.0-only */
#include <stdint.h>
#include "catalog.h"
static void boot_requested(uint32_t reset_reason);
#define APP_BOOT_HOOK boot_requested
#define FELUCCA_UAC 0
#define CV_MAX (240u * 16u) /* The cards and recovery use one FONT_S text row. */
#define APP_NAME "FM1 BOOTMANAGER"
#include "platform.c"

#define REQUEST_MAGIC 0x314D4246u
#define RETURN_MAGIC 0x32524D46u
#define RESET_COLD 1u
#define RESET_WATCHDOG 4u
#define RESET_SOFT 0x40u
#define BOOT_CHECKSUM 0xBAD00001u
#define BOOT_WATCHDOG 0xBAD00002u
#define BOOT_RETURNED 0xBAD00003u
static volatile struct {
    uint32_t image, inverse, magic;
    uint32_t observed;
} request __attribute__((section(".boot_request")));
static const struct fb_catalog *const catalog = (const void *)FB_DIRECTORY;

static void boot_requested(uint32_t reset_reason)
{
    uint32_t index = request.image;
    int pending = request.magic == REQUEST_MAGIC && request.inverse == ~index;
    int returned = request.magic == RETURN_MAGIC && request.inverse == ~RETURN_MAGIC;
    request.magic = 0;                  /* consume before reading or executing the target */
    request.observed = 0;
    if (returned && (reset_reason & RESET_SOFT)) {
        request.observed = BOOT_RETURNED;
        return;
    }
    if ((reset_reason & RESET_WATCHDOG) && (!(reset_reason & RESET_SOFT) || !pending)) {
        request.observed = BOOT_WATCHDOG;
        return;
    }
    if (!fb_catalog_ok(catalog)) return;
    if (!pending || (reset_reason & RESET_COLD && !(reset_reason & RESET_SOFT))) {
        /* The emulator's bare app entry can report zero for a cold start. */
        if ((reset_reason && reset_reason != RESET_COLD) || !catalog->autoboot) return;
        index = catalog->autoboot - 1;
    }
    if (index >= catalog->count) return;
    fm1_input_init();
    uint32_t started = fm1_ticks();
    const uint32_t menu_keys = (1u << BTN_HOME) | (1u << BTN_EDIT);
    do {
        fm1_wdt_feed();
        fm1_input_scan();
        if ((fm1_in.buttons & menu_keys) == menu_keys ||
            (fm1_in.buttons & (1u << BTN_OCT_DOWN))) return;
    } while (fm1_ticks() - started < 30u * 1000u * FM1_TICKS_PER_US);

    const struct fb_image *image = &catalog->images[index];
    if (fb_crc32((const void *)(uintptr_t)image->address, image->size) != image->crc) {
        request.observed = BOOT_CHECKSUM;
        return;
    }
    request.observed = 0xB0070000u | index;
    bootguard_clear(&bootguard);
    fm1_irq_off();
    fm1_wdt_feed();
    ((void (*)(uint32_t))(uintptr_t)image->address)(fm1_boot_param());
    request.inverse = ~RETURN_MAGIC;
    request.magic = RETURN_MAGIC;
    fm1_reboot();
}

static void app_audio(int32_t *out, uint32_t frames)
{
    for (uint32_t i = 0; i < frames * 2u; i++) out[i] = 0;
}

static void index_text(char text[8], unsigned index, unsigned count)
{
    unsigned values[2] = { index + 1u, count };
    unsigned j = 0;
    for (unsigned i = 0; i < 2; i++) {
        if (values[i] >= 10u) text[j++] = (char)('0' + values[i] / 10u);
        text[j++] = (char)('0' + values[i] % 10u);
        if (!i) text[j++] = '/';
    }
    text[j] = '\0';
}

#define CARD_BACKGROUND RGB(9, 18, 24)

static void card_text(unsigned x, unsigned y, unsigned width, const char *label, uint16_t color, int centered)
{
    int left = centered ? ((int)width - text_w(&FONT_S, label)) / 2 : 0;
    cv_begin(width, FONT_S.h, CARD_BACKGROUND);
    cv_text(left, 0, &FONT_S, label, color);
    cv_blit(x, y);
}

static void draw_card(unsigned index, unsigned count)
{
    const uint16_t dim = RGB(114, 143, 151);
    const uint16_t cyan = RGB(117, 224, 213);
    const uint16_t amber = RGB(252, 188, 118);
    lcd_fill(0, 0, 240, 240, CARD_BACKGROUND);
    lcd_fill(16, 16, 208, 1, dim);
    card_text(16, 22, 208, "FM1 BOOTMANAGER", C_WHITE, 0);
    if (!count) {
        card_text(0, 94, 240, "No firmware images", C_WHITE, 1);
        lcd_sync();
        return;
    }

    const struct fb_image *image = &catalog->images[index];
    uint16_t accent = image->icon & 1u ? amber : cyan;
    lcd_fill(76, 53, 88, 80, RGB(22, 39, 46));
    lcd_fill(76, 131, 88, 2, accent);
    if (image->icon & 1u) {
        for (unsigned i = 0; i < 3; i++) {
            lcd_fill(92 + 20 * i, 78, 14, 14, accent);
            lcd_fill(92 + 20 * i, 98, 14, 14, i == 1 ? C_WHITE : accent);
        }
    } else {
        lcd_fill(91, 99, 14, 3, accent);
        lcd_fill(104, 75, 3, 27, accent);
        lcd_fill(106, 75, 25, 3, accent);
        lcd_fill(130, 75, 3, 27, accent);
        lcd_fill(132, 99, 16, 3, accent);
    }
    if (index) card_text(23, 87, 24, "<", dim, 1);
    if (index + 1u < count) card_text(193, 87, 24, ">", dim, 1);
    card_text(6, 145, 228, image->name, C_WHITE, 1);
    char label[8];
    index_text(label, index, count);
    card_text(0, 168, 240, label, dim, 1);

    lcd_fill(16, 197, 208, 1, dim);
    const char *prompt = "Turn SELECT     SEL boot";
    if (request.observed == BOOT_CHECKSUM) prompt = "Image checksum failed";
    else if (request.observed == BOOT_WATCHDOG) prompt = "Watchdog reset";
    else if (request.observed == BOOT_RETURNED) prompt = "Firmware returned";
    else if (catalog->autoboot == index + 1) prompt = "AUTO BOOT       SEL boot";
    card_text(16, 206, 208, prompt, dim, 1);
    lcd_sync();
}

static void app_main(void)
{
    unsigned count = fb_catalog_ok(catalog) ? catalog->count : 0;
    unsigned index = count && catalog->autoboot ? catalog->autoboot - 1 : 0;
    uint32_t previous = fm1_in.buttons;
    draw_card(index, count);
    for (;;) {
        platform_poll();
        if (!count) continue;
        int step = fm1_enc_take(ENC_SELECT) + fm1_enc_take(ENC_PRESETS);
        if (step) {
            int next = (int)index + step;
            if (next < 0) next = 0;
            if ((unsigned)next >= count) next = (int)count - 1;
            if ((unsigned)next != index) {
                index = (unsigned)next;
                request.observed = 0;
                draw_card(index, count);
            }
        }
        uint32_t buttons = fm1_in.buttons;
        if (buttons & ~previous & (1u << BTN_SEL)) {
            fm1_audio_stop();
            usb_detach();
            fm1_delay_ms(30);
            bootguard_clear(&bootguard);
            request.image = index;
            request.inverse = ~index;
            request.magic = REQUEST_MAGIC;
            fm1_irq_off();
            fm1_reboot();
        }
        previous = buttons;
    }
}
