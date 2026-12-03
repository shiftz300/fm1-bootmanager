/* SPDX-License-Identifier: GPL-3.0-only */
#include "platform.c"

#ifndef EXAMPLE_NAME
#define EXAMPLE_NAME "Independent firmware"
#endif
#ifndef EXAMPLE_ID
#define EXAMPLE_ID 1
#endif

static void app_audio(int32_t *out, uint32_t frames)
{
    for (uint32_t i = 0; i < 2u * frames; i++) out[i] = 0;
}

static volatile uint32_t example_marker __attribute__((section(".example_marker")));
static void app_main(void)
{
    example_marker = 0x464D3100u | EXAMPLE_ID;
    uint16_t accent = EXAMPLE_ID & 1 ? RGB(117, 224, 213) : RGB(252, 188, 118);
    lcd_fill(0, 0, 240, 240, RGB(9, 18, 24));
    lcd_fill(38, 62, 164, 2, accent);
    draw_text_box(0, 86, 240, &FONT_S, EXAMPLE_NAME, accent, 1);
    draw_text_box(0, 123, 240, &FONT_S, "Independent firmware", C_WHITE, 1);
    draw_text_box(0, 198, 240, &FONT_S, "HOME  Boot menu", C_WHITE, 1);
    lcd_sync();
    while (!(fm1_in.buttons & (1u << BTN_HOME))) platform_poll();
    fm1_audio_stop();
    usb_detach();
    bootguard_clear(&bootguard);
    fm1_irq_off();
    fm1_reboot();
}
