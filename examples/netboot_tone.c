/* SPDX-License-Identifier: GPL-3.0-only */
#define APP_NAME "KURA RAM TONE"
#define FELUCCA_UAC 0
#define CV_MAX (240u * 16u)
#include "platform.c"

static unsigned phase;
static volatile uint32_t played;
static volatile uint32_t entered __attribute__((section(".nb_probe")));

static void app_audio(int32_t *out, uint32_t frames)
{
    for (unsigned i = 0; i < frames; ++i) {
        phase = (phase + 327u) & 32767u;
        int32_t tri = phase < 16384u ? (int32_t)phase : (int32_t)(32767u - phase);
        int32_t value = (played < 44100u * 2u) ? (tri - 8192) / 2 : 0;
        out[2u * i] = out[2u * i + 1u] = value;
        ++played;
    }
}

static void app_main(void)
{
    entered = 0x4B524231u;
    draw_text_box(0, 100, 240, &FONT_S, "KURA RAM TONE", C_WHITE, 1);
    for (;;) {
        platform_poll();
        if (fm1_in.buttons & (1u << BTN_HOME)) {
            fm1_audio_stop();
            usb_detach();
            bootguard_clear(&bootguard);
            fm1_reboot();
        }
    }
}
