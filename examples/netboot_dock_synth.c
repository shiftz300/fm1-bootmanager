/* SPDX-License-Identifier: GPL-3.0-only */
/* Standalone RAM host for the Dock versions of Scintilla and CS-1. */
#define APP_NAME "RAM SYNTH"
#define FELUCCA_UAC 0
#define CV_MAX (240u * 96u)
#include "platform.c"
#include "hb_module.h"

extern const hb_module_t hb_module;
extern uint32_t _synth_bss_start[], _synth_bss_end[];
static int synth_ready;
static uint8_t held_note[27];

static const felucca_font_t *host_font(uint32_t big)
{
    return big ? &FONT_L : &FONT_S;
}

static uint32_t host_ms(void) { return fm1_ms; }
static void host_log(const char *s) { (void)s; }
static void host_led(uint32_t id, uint32_t on) { fm1_led_key(id, on != 0); }
static void host_cvb(int32_t w, int32_t h, uint16_t color) { cv_begin(w, h, color); }
static void host_blit(int32_t x, int32_t y) { cv_blit(x, y); }
static void host_fill(int32_t x, int32_t y, int32_t w, int32_t h, uint16_t color) { lcd_fill(x, y, w, h, color); }
static void host_text(int32_t x, int32_t y, int32_t w, uint32_t big, const char *s, uint16_t color, uint32_t center)
{
    draw_text_box(x, y, w, host_font(big), s, color, center);
}
static void host_cvtext(int32_t x, int32_t y, uint32_t big, const char *s, uint16_t color)
{
    cv_text(x, y, host_font(big), s, color);
}
static int32_t host_text_w(uint32_t big, const char *s) { return text_w(host_font(big), s); }
static int no_load(void *p, uint32_t n) { (void)p; (void)n; return -1; }
static void no_save(const void *p, uint32_t n) { (void)p; (void)n; }
static int no_bank_save(const void *p, uint32_t n) { no_save(p, n); return -1; }
static int no_worker(void (*fn)(uint32_t), uint32_t arg) { (void)fn; (void)arg; return 0; }
static int no_join(void) { return -1; }
static uint32_t no_sense(void) { return 0; }
static void no_sense_set(uint32_t on, uint32_t drive, uint32_t curve, uint32_t ceil)
{
    (void)on; (void)drive; (void)curve; (void)ceil;
}
static int no_key_sense(uint32_t key, hb_key_sense_t *out) { (void)key; (void)out; return -1; }
static void host_key_base(uint32_t note) { (void)note; }
static void host_play_entry(void (*play)(uint32_t, uint32_t)) { (void)play; }
static uint32_t host_key_note(uint32_t note, uint32_t key, uint32_t vel)
{
    if (key >= 27u) return HB_NO_NOTE;
    if (vel) held_note[key] = note < 128u ? (uint8_t)note : HB_NO_NOTE;
    return held_note[key];
}

static const hb_host_t host = {
    .abi = HB_ABI, .size = sizeof host, .ms = host_ms, .ticks = fm1_ticks, .log = host_log,
    .fill = host_fill, .text = host_text, .cv_begin = host_cvb, .cv_rect = cv_rect, .cv_line = cv_line,
    .cv_text = host_cvtext, .cv_blit = host_blit, .led = host_led, .load = no_load, .save = no_save,
    .midi_send = midi_send, .text_w = host_text_w, .bank_load = no_load, .bank_save = no_bank_save,
    .c1_run = no_worker, .c1_wait = no_join, .sense_keys = no_sense, .sense_set = no_sense_set,
    .key_sense = no_key_sense, .board = HB_BOARD_FM1, .key_base = host_key_base, .key_note = host_key_note,
    .play_entry = host_play_entry
};

static void app_audio(int32_t *out, uint32_t frames)
{
    if (synth_ready) hb_module.render(out, frames);
}

static void app_main(void)
{
    for (uint32_t *d = _synth_bss_start; d < _synth_bss_end; ++d) *d = 0;
    if (hb_module.init(&host)) fm1_reboot();
    synth_ready = 1;
    hb_module.draw(1);
    uint32_t old_notes = fm1_in.notes, old_buttons = fm1_in.buttons;
    uint32_t home_at = fm1_ms;
    for (;;) {
        platform_poll();
        uint32_t notes = fm1_in.notes, buttons = fm1_in.buttons;
        uint32_t edge = notes ^ old_notes;
        while (edge) {
            unsigned key = (unsigned)__builtin_ctz(edge);
            uint32_t bit = 1u << key;
            hb_module.ui((notes & bit ? HB_EV_KEY_DOWN : HB_EV_KEY_UP) | key, 0);
            edge &= ~bit;
        }
        old_notes = notes;
        edge = buttons ^ old_buttons;
        while (edge) {
            unsigned button = (unsigned)__builtin_ctz(edge);
            uint32_t bit = 1u << button;
            int down = (buttons & bit) != 0;
            if (button == BTN_HOME && down) home_at = fm1_ms;
            hb_module.ui((down ? HB_EV_BTN_DOWN : HB_EV_BTN_UP) | button, 0);
            edge &= ~bit;
        }
        old_buttons = buttons;
        if ((buttons & (1u << BTN_HOME)) && fm1_ms - home_at >= 900u) {
            fm1_audio_stop();
            hb_module.release();
            usb_detach();
            bootguard_clear(&bootguard);
            fm1_reboot();
        }
        for (unsigned i = ENC_SELECT; i <= ENC_PRESETS; ++i) {
            int step = fm1_enc_take(i);
            if (step) hb_module.ui(HB_EV_ENC | i, step);
        }
        uint8_t st, d1, d2;
        while (midi_get(&st, &d1, &d2)) hb_module.midi(st, d1, d2);
        hb_module.draw(0);
    }
}
