/* SPDX-License-Identifier: GPL-3.0-only */
#define APP_NAME "FM1 NETBOOT"
#define FELUCCA_UAC 0
#define FELUCCA_START_AUDIO 0
#define FELUCCA_OTA 0
#define FELUCCA_SINGLE_CORE 1
#define FELUCCA_FIXED_SMALL_FONT 1
#define CV_MAX (240u * 16u)
#ifdef NETBOOT_USB_TEST
#define APP_SYSEX nb_usb_frame
#endif
#ifdef NETBOOT_SHARED_NOR
#include "netboot_layout.h"
/* fm1_irq_init replaces the SPL parameter block with interrupt vectors. */
static uint32_t nb_spl[4] __attribute__((section(".noinit")));
static void capture_spl(void)
{
    const volatile uint32_t *p = *(const volatile uint32_t *volatile *)0x01c07f28u;
    for (unsigned i = 0; i < 4; ++i)
        nb_spl[i] = (uintptr_t)p == 0x01c7fe08u ? p[i] : 0;
}
#define APP_CAPTURE_BOOT_INFO capture_spl
#undef FL_RANGE_OK
#define FL_RANGE_OK(off,n) FL_IN(off, n, NB_LOCAL_RECORD, NB_SLOT_HI)
#endif
#ifdef NETBOOT_NATIVE_INSTALLER
#undef FL_RANGE_OK
#define FL_RANGE_OK(off,n) FL_IN(off,n,0x4000u,0xff000u)
#endif
#include "platform.c"
#include "netboot_layout.h"
#include "netboot_config.h"
#include "kura/object_client.h"
#include "kura_auth.h"
#include "crypto/bt_sha256.h"

static kura_object_client client;
#ifdef NETBOOT_CATALOG
enum { LEGACY_NONE, LEGACY_CACHED, LEGACY_STALE };
static unsigned legacy_catalog;
#endif

#ifdef NETBOOT_USB_TEST
/* Each test fragment fits one USB bulk transfer. Groups of up to seven
 * bytes carry a mask for their high bits. */
static uint8_t packet[KURA_OBJECT_PACKET];
static uint8_t fragments[(KURA_OBJECT_PACKET + 31u) / 32u];
static uint16_t packet_serial;
static uint16_t packet_total;
static uint16_t packet_used;

static int nb_usb_frame(const uint8_t *p, uint32_t n)
{
    if (!n || p[0] != 0x7Du) return 0;
    if (n < 8u) return 1;
    uint16_t serial = p[1] | (uint16_t)p[2] << 7;
    uint32_t fragment = p[3];
    uint32_t entire = p[4] | (uint32_t)p[5] << 7;
    uint32_t at = fragment * 32u;
    if (!serial || serial < packet_serial || entire > sizeof packet || at >= entire) return 1;
    uint32_t bytes = entire - at < 32u ? entire - at : 32u;
    if (n != 6u + bytes + (bytes + 6u) / 7u) return 1;
    if (serial != packet_serial) {
        memset(fragments, 0, sizeof fragments);
        packet_serial = serial;
        packet_total = (uint16_t)entire;
        packet_used = 0;
    }
    if (entire != packet_total || fragments[fragment]) return 1;
    const uint8_t *encoded = p + 6;
    for (uint32_t i = 0; i < bytes;) {
        uint32_t high = *encoded++;
        for (unsigned j = 0; j < 7u && i < bytes; ++j, ++i)
            packet[at + i] = *encoded++ | (((high >> j) & 1u) << 7);
    }
    fragments[fragment] = 1;
    packet_used += (uint16_t)bytes;
    if (packet_used == entire)
        kura_object_receive(&client, packet, packet_used);
    return 1;
}

#ifdef NETBOOT_CATALOG
static volatile uint32_t nb_test_sends;
static uint8_t nb_test_last_id[8];
#endif

static void nb_test_send(void *unused, const uint8_t *p, size_t n)
{
    (void)unused; (void)p; (void)n;
#ifdef NETBOOT_CATALOG
    if (memcmp(nb_test_last_id, p + 8, sizeof nb_test_last_id)) {
        memcpy(nb_test_last_id, p + 8, sizeof nb_test_last_id);
        ++nb_test_sends;
    }
#endif
}
static void nb_test_hmac(void *unused, const uint8_t *p, size_t n, uint8_t out[32])
{
    (void)unused;
    kura_hmac(nb_object_key, p, (unsigned)n, out);
}
static int transport_open(void)
{
    const kura_object_io io = {.send = nb_test_send, .hmac = nb_test_hmac, .read_window = 1};
    packet_used = 0;
    packet_serial = 0;
    return kura_object_init(&client, &io, 0x464d314e45544200ULL);
}
#ifdef NETBOOT_CATALOG
static int transport_ready(void) { return client.io.send != 0; }
#endif
static void transport_poll(void) {}
static void transport_close(void) {}
#elif defined(NETBOOT_LOCAL_EMU)
/* A native simulator can exchange real KOW1 datagrams with a loopback node.
 * The simulator services this mailbox between CPU slices. */
static struct {
    volatile uint32_t tx_bytes, rx_bytes;
    uint8_t tx[KURA_OBJECT_PACKET], rx[KURA_OBJECT_PACKET];
} nb_local_emu;

static void local_emu_send(void *unused, const uint8_t *p, size_t n)
{
    (void)unused;
    if (nb_local_emu.tx_bytes) return;
    memcpy(nb_local_emu.tx, p, n);
    __asm__ volatile("" ::: "memory");
    nb_local_emu.tx_bytes = (uint32_t)n;
}

static void local_emu_hmac(void *unused, const uint8_t *p, size_t n, uint8_t out[32])
{
    (void)unused;
    kura_hmac(nb_object_key, p, (unsigned)n, out);
}

static int transport_open(void)
{
    const kura_object_io io = {.send = local_emu_send, .hmac = local_emu_hmac, .read_window = 1};
    nb_local_emu.tx_bytes = 0;
    nb_local_emu.rx_bytes = 0;
    return kura_object_init(&client, &io, 0x464d314e45544200ULL);
}

static int transport_ready(void) { return client.io.send != 0; }
static void transport_poll(void)
{
    uint32_t n = nb_local_emu.rx_bytes;
    if (!n) return;
    __asm__ volatile("" ::: "memory");
    if (n <= sizeof nb_local_emu.rx) kura_object_receive(&client, nb_local_emu.rx, n);
    nb_local_emu.rx_bytes = 0;
}
static void transport_close(void) {}
#else
#include "kura_net.h"
#include "object_io.h"
#include "fm1_ble.h"
#include "ble_vm.h"

static uint32_t dma[1024] __attribute__((section(".nb_dma"), aligned(4)));

void kura_packet(const uint8_t *p, unsigned n)
{
    kura_object_receive(&client, p, n);
}
static int read_trim(void *unused, uint32_t at, uint8_t *dst, uint32_t bytes)
{
    (void)unused;
    return st_read(at, dst, bytes);
}
static int transport_open(void)
{
    static int radio_started;
    if (!radio_started) {
        struct ble_vm_info info;
        struct ble_rf_trims trims;
        if (!ble_vm_scan(read_trim, 0, &info, &trims, 0, 0)) {
#ifdef NB_RF_COPY
            if (!ble_rf_copy_ok(NB_RF_COPY)) return 0;
            ble_rf_copy_get(NB_RF_COPY, &trims);
#else
            return 0;
#endif
        }
        /* The board Wi-Fi stack allows the radio three seconds to settle at power-on. */
        uint32_t settle = fm1_ms;
        while (fm1_ms - settle < 3000u) {
            platform_poll();
            if (fm1_in.buttons & (1u << BTN_HOME)) return 0;
        }
        fm1_rf_cal_mode = 2;
        fm1_ble_rf_init(trims.x106, trims.x107, trims.x108, trims.x187);
        radio_started = 1;
    }
    uint32_t start = fm1_ms;
    for (unsigned attempt = 0; attempt < 3 && fm1_ms - start < 60000u; ++attempt) {
        kn_start(nb_ssid, nb_password, NB_IP, NB_PORT, dma, sizeof dma);
        while (kn_state() == 0 && fm1_ms - start < 60000u) {
            platform_poll();
            if (fm1_in.buttons & (1u << BTN_HOME)) {
                kn_stop();
                return 0;
            }
            kn_poll();
        }
        if (kura_fm1_object_open(&client, nb_object_key)) return 1;
        kn_stop();
    }
    return 0;
}
#ifdef NETBOOT_CATALOG
static int transport_ready(void) { return kn_state() == 1; }
#endif
static void transport_poll(void) { kn_poll(); }
static void transport_close(void) { kn_stop(); }
#endif

static void message(const char *text)
{
#ifdef NETBOOT_CATALOG
    draw_text_box(0, 199, 240, &FONT_S, text, C_WHITE, 1);
#else
    draw_text_box(0, 108, 240, &FONT_S, text, C_WHITE, 1);
#endif
}

static int wait_object(void)
{
    while (client.result == KURA_OBJECT_PENDING) {
        platform_poll();
        if (fm1_in.buttons & (1u << BTN_HOME)) {
            kura_object_cancel(&client);
            break;
        }
        transport_poll();
        kura_object_poll(&client, fm1_ms);
    }
    return client.result == KURA_OBJECT_OK;
}

static int verify_sha(const uint8_t expected[32], const uint8_t *p, uint32_t n)
{
    struct bt_sha256 hash;
    uint8_t digest[32];
    bt_sha256_init(&hash);
    while (n) {
        uint32_t block = n > 4096u ? 4096u : n;
        bt_sha256_add(&hash, p, block);
        fm1_wdt_feed();
        p += block;
        n -= block;
    }
    bt_sha256_done(&hash, digest);
    return memcmp(digest, expected, sizeof digest) == 0;
}

#ifdef NETBOOT_SHARED_NOR
#include "shared_nor.h"
#endif

#ifdef NETBOOT_NATIVE_INSTALLER
#include "native_install.h"
#endif

static const char *load_ram(const char *object, const uint8_t manifest_sha[32], uint32_t *entry, const char *title)
{
    if (kura_object_stat(&client, object) != KURA_OBJECT_PENDING || !wait_object()) return "Kura object unavailable";
    kura_object_info info = client.info;
    struct nb_header header;
    if (info.bytes < sizeof header || kura_object_read(&client, object, info, 0, &header, sizeof header) != KURA_OBJECT_PENDING ||
        !wait_object()) return "Manifest read failed";
    if (!verify_sha(manifest_sha, (const uint8_t *)&header, sizeof header)) return "Manifest SHA mismatch";
    if (header.board != NB_BOARD_FM1 || header.abi != NB_ABI_FELUCCA || header.reserved[1] ||
        (header.load & 3u) || header.load < NB_LOAD_MIN || header.load >= NB_RAM_END ||
        header.entry != header.load || header.bytes < 32u || (header.bytes & 3u) ||
        header.bytes > NB_RAM_END - header.load) return "RAM layout rejected";
    uint32_t payload_at = sizeof header;
#ifdef NETBOOT_SHARED_NOR
    if (!memcmp(header.magic, "KRB2", 4)) {
        const char *error = install_slot(object, info, &header, &payload_at);
        if (error) return error;
    } else
#endif
    if (memcmp(header.magic, "KRB1", 4) || header.reserved[0] ||
        header.bytes != info.bytes - sizeof header) return "Image layout rejected";
    message("Downloading to RAM");
    uint8_t *target = (void *)(uintptr_t)header.load;
#ifdef NETBOOT_CATALOG
    if (legacy_catalog == LEGACY_CACHED) legacy_catalog = LEGACY_STALE;
#endif
    if (kura_object_read(&client, object, info, payload_at, target, header.bytes) != KURA_OBJECT_PENDING ||
        !wait_object()) return "Firmware read failed";
    message("Checking firmware");
    if (!verify_sha(header.digest, target, header.bytes)) return "Firmware SHA mismatch";
    if (memcmp(target, "\x04\x81\x80\x00", 4)) return "Entry rejected";
#ifdef NETBOOT_SHARED_NOR
    {
        const char *error;
        if (header.bytes > slot_remaining(slot_table.parts, header.reserved[0])) {
            struct nb_catalog_row row = {0};
            memcpy(row.title, title, sizeof row.title);
            for (unsigned i = 0; i < sizeof row.object && object[i]; ++i) row.object[i] = object[i];
            memcpy(row.manifest_sha, manifest_sha, sizeof row.manifest_sha);
            error = nor_ready();
            if (!error) error = remember_network(&row);
        } else {
            error = install_local(&header, title, target);
        }
        if (error) return error;
    }
#endif
    *entry = header.entry;
    return 0;
}

#ifndef NETBOOT_XIP_EXEC_MIN
#define NETBOOT_XIP_EXEC_MIN 0u
#endif

static void jump_to_ram(uint32_t entry, int release_select)
{
    /* SEL belongs to the picker. On a fast local load its release can otherwise
     * reach Drumlab as a fresh press and put the pads into pattern-chain mode. */
    while (release_select && (fm1_in.buttons & (1u << BTN_SEL))) platform_poll();
    lcd_sync();
    fm1_audio_stop();
    usb_detach();
    fm1_irq_off();
    FM1_T5_CON = 0;
    bootguard_clear(&bootguard);
#ifdef NETBOOT_SHARED_NOR
    fm1_guard_pc(NETBOOT_XIP_EXEC_MIN, FL_XIP(NB_SLOT_HI) - 1u, entry, NB_RAM_END - 1u);
#else
    fm1_guard_pc(NETBOOT_XIP_EXEC_MIN, (uint32_t)(uintptr_t)_etext, entry, NB_RAM_END - 1u);
#endif
    /* The entry stub is still on our stack when the target installs its own USP and SSP.
     * Keep the lower guards and extend both upper bounds to the application RAM limit. */
    fm1__dbg_unlock();
    /* The target owns low SRAM again. Its .bss may include our old stack
     * guard pages; the target installs its own fences during startup. */
    FM1_C0_WR_LIMIT_EN &= ~3u;
    FM1_EMU_USP_H = NB_RAM_END - 1u;
    FM1_EMU_SSP_H = NB_RAM_END - 1u;
    __asm__ volatile("csync" ::: "memory");
    fm1__dbg_lock();
    fm1_guard_unlock_top();
    uint32_t param = fm1_boot_param();
    __asm__ volatile("csync" ::: "memory");
    ((void (*)(uint32_t))(uintptr_t)entry)(param);
    fm1_reboot();
}

#ifdef NETBOOT_CATALOG
static kura_object_info catalog_info;
static struct nb_catalog_header catalog_header;
static struct nb_catalog_row catalog_rows[NB_CATALOG_PAGE_ROWS];
static struct nb_catalog_page catalog_read_buffer;
/* The old whole-catalog format can share the download area after the cover.
 * Keep the active six rows in separate storage when replacing it with firmware. */
#define NB_LEGACY_CACHE_AT (NB_LOAD_MIN + ((sizeof(struct nb_icon) + 3u) & ~3u))
_Static_assert(NB_LEGACY_CACHE_AT + sizeof(struct nb_legacy_catalog) <= NB_RAM_END,
               "Cover and legacy catalog fit in download SRAM");
static struct nb_legacy_catalog *const legacy_cache = (void *)(uintptr_t)NB_LEGACY_CACHE_AT;
static unsigned catalog_count;

static const char *catalog_name(void)
{
#ifdef NETBOOT_SEALED_INSTALLER
    return NI_CATALOG;
#else
#ifdef NETBOOT_NATIVE_INSTALLER
    if (nb_device_key & 0x10000u) return "fm1-resident";
#endif
    return nb_catalog_object;
#endif
}

static int catalog_field_ok(const char *s, unsigned capacity, int object)
{
    unsigned i = 0;
    for (; i < capacity && s[i]; ++i) {
        char c = s[i];
        if (object) {
            if (!(c >= 'a' && c <= 'z') && !(c >= '0' && c <= '9') && c != '_' && c != '-') return 0;
        } else if (c < ' ' || c > '~') return 0;
    }
    if (!i || (!object && i == capacity)) return 0;
    for (; i < capacity; ++i)
        if (s[i]) return 0;
    return 1;
}

static int catalog_rows_ok(const struct nb_catalog_row *rows, unsigned count)
{
    for (unsigned i = 0; i < count; ++i) {
        if (!catalog_field_ok(rows[i].title, sizeof rows[i].title, 0) ||
            !catalog_field_ok(rows[i].object, sizeof rows[i].object, 1)) return 0;
    }
    return 1;
}

static int catalog_tag_ok(const uint8_t *expected, const uint8_t *const *parts, const uint32_t *sizes, uint32_t count)
{
    uint8_t mac[NB_CATALOG_TAG], diff = 0;
    bt_hmac_sha256(nb_catalog_key, sizeof nb_catalog_key, parts, sizes, count, mac);
    for (unsigned i = 0; i < NB_CATALOG_TAG; ++i) diff |= mac[i] ^ expected[i];
    return diff == 0;
}

static int catalog_read(uint32_t offset, void *buf, uint32_t bytes)
{
    return kura_object_read(&client, catalog_name(), catalog_info, offset, buf, bytes) == KURA_OBJECT_PENDING &&
           wait_object();
}

static int load_legacy_catalog(void)
{
    struct nb_legacy_catalog *catalog = legacy_cache;
    if (catalog_info.bytes > sizeof *catalog || !catalog_read(0, catalog, catalog_info.bytes)) return 0;
    if (memcmp(catalog->magic, "KRC1", 4) || catalog->reserved || catalog->count > NB_LEGACY_CATALOG_MAX) return 0;
    uint32_t signed_bytes = NB_LEGACY_CATALOG_HEADER + catalog->count * NB_CATALOG_ROW;
    if (catalog_info.bytes != signed_bytes + NB_CATALOG_TAG) return 0;
    const uint8_t *data = (const uint8_t *)catalog;
    if (!catalog_tag_ok(data + signed_bytes, &data, &signed_bytes, 1) ||
        !catalog_rows_ok(catalog->rows, catalog->count)) return 0;
    catalog_count = catalog->count;
    legacy_catalog = LEGACY_CACHED;
    return 1;
}

static int ensure_transport(void)
{
    if (transport_ready()) return 1;
    message("Connecting to Kura");
    if (transport_open()) return 1;
    transport_close();
    return 0;
}

static const char *fetch_page(unsigned index)
{
    unsigned first = index * NB_CATALOG_PAGE_ROWS;
    unsigned count = catalog_count - first;
    if (count > NB_CATALOG_PAGE_ROWS) count = NB_CATALOG_PAGE_ROWS;
    if (legacy_catalog != LEGACY_NONE) {
        if (legacy_catalog == LEGACY_STALE && (!ensure_transport() || !load_legacy_catalog()))
            return "Page unavailable";
        memcpy(catalog_rows, legacy_cache->rows + first, count * NB_CATALOG_ROW);
        return 0;
    }

    if (!ensure_transport()) return "Network unavailable";
    struct nb_catalog_page *page = &catalog_read_buffer;
    uint32_t offset = NB_CATALOG_HEADER + index * NB_CATALOG_PAGE_BYTES;
    if (!catalog_read(offset, page, sizeof *page)) return "Page unavailable";
    uint8_t page_index[4] = {index, index >> 8, index >> 16, index >> 24};
    const uint8_t *parts[] = {(const uint8_t *)&catalog_header, page_index, (const uint8_t *)page->rows};
    const uint32_t sizes[] = {sizeof catalog_header - sizeof catalog_header.tag, sizeof page_index, sizeof page->rows};
    if (!catalog_tag_ok(page->tag, parts, sizes, 3) || !catalog_rows_ok(page->rows, count))
        return "Catalog page rejected";
    memcpy(catalog_rows, page->rows, count * NB_CATALOG_ROW);
    return 0;
}

static const char *fetch_catalog(void)
{
    legacy_catalog = LEGACY_NONE;
    catalog_count = 0;
    if (!ensure_transport()) return "Network unavailable";
    message("Loading firmware");
    if (kura_object_stat(&client, catalog_name()) != KURA_OBJECT_PENDING || !wait_object())
        return "Catalog unavailable";
    catalog_info = client.info;
    if (catalog_info.bytes < NB_LEGACY_CATALOG_HEADER + NB_CATALOG_TAG)
        return "Catalog size rejected";
    uint32_t prefix = catalog_info.bytes < sizeof catalog_header ? catalog_info.bytes : sizeof catalog_header;
    if (!catalog_read(0, &catalog_header, prefix)) return "Catalog read failed";
    if (!memcmp(catalog_header.magic, "KRC1", 4)) {
        if (!load_legacy_catalog()) return "Catalog rejected";
    } else {
        uint32_t bytes = catalog_info.bytes - prefix;
        uint32_t pages = bytes / NB_CATALOG_PAGE_BYTES;
        uint32_t count = catalog_header.count;
        const uint8_t *header = (const uint8_t *)&catalog_header;
        const uint32_t signed_bytes = sizeof catalog_header - sizeof catalog_header.tag;
        if (prefix != sizeof catalog_header || memcmp(catalog_header.magic, "KRC2", 4) ||
            bytes % NB_CATALOG_PAGE_BYTES ||
            count / NB_CATALOG_PAGE_ROWS + (count % NB_CATALOG_PAGE_ROWS != 0) != pages ||
            !catalog_tag_ok(catalog_header.tag, &header, &signed_bytes, 1)) return "Catalog rejected";
        catalog_count = count;
    }
    return catalog_count ? fetch_page(0) : 0;
}

#define NB_MENU_BG RGB(9, 18, 24)
#define NB_MENU_ACCENT RGB(117, 224, 213)

enum { ICON_NONE, ICON_STAT, ICON_READ, ICON_READY, ICON_MISSING };
static struct nb_icon *const icon = (void *)(uintptr_t)NB_LOAD_MIN;
static unsigned icon_state;
static uint32_t icon_started;
static uint8_t icon_manifest[32];
static char icon_object[sizeof ((struct nb_catalog_row *)0)->object + 1u];

static int icon_pending(void)
{
    return icon_state == ICON_STAT || icon_state == ICON_READ;
}

static void icon_cancel(void)
{
    if (icon_pending()) {
        kura_object_cancel(&client);
        icon_state = ICON_NONE;
    }
}

static void icon_select(const struct nb_catalog_row *row)
{
    char object[sizeof icon_object] = {0};
    if (!memcmp(row->object, "fm1i-", 5)) {
        memcpy(object, row->object, sizeof row->object);
        object[3] = 'c';
    } else {
        memcpy(object, "icon-", 5);
        const char hex[] = "0123456789abcdef";
        for (unsigned i = 0; i < NB_ICON_KEY_BYTES; ++i) {
            object[5 + i * 2] = hex[row->manifest_sha[i] >> 4];
            object[6 + i * 2] = hex[row->manifest_sha[i] & 15];
        }
    }
    if (icon_state != ICON_NONE && !memcmp(icon_object, object, sizeof icon_object) &&
        !memcmp(icon_manifest, row->manifest_sha, sizeof icon_manifest)) return;
    icon_cancel();
    memcpy(icon_manifest, row->manifest_sha, sizeof icon_manifest);
    memcpy(icon_object, object, sizeof icon_object);
    icon_started = fm1_ms;
    icon_state = transport_ready() && kura_object_stat(&client, icon_object) == KURA_OBJECT_PENDING
               ? ICON_STAT : ICON_MISSING;
}

static int icon_poll(void)
{
    if (!icon_pending()) return 0;
    kura_object_poll(&client, fm1_ms);
    if (client.result == KURA_OBJECT_PENDING) {
        if (fm1_ms - icon_started < 1800) return 0;
        kura_object_cancel(&client);
    }
    if (icon_state == ICON_STAT && client.result == KURA_OBJECT_OK && client.info.bytes == sizeof *icon &&
        kura_object_read(&client, icon_object, client.info, 0, icon, sizeof *icon) == KURA_OBJECT_PENDING) {
        icon_state = ICON_READ;
        return 0;
    }
    const uint8_t *wire = (const uint8_t *)icon;
    const uint32_t bytes = sizeof *icon - sizeof icon->tag;
    icon_state = icon_state == ICON_READ && client.result == KURA_OBJECT_OK &&
                 !memcmp(icon->magic, "ICN1", 4) && !memcmp(icon_manifest, icon->manifest_sha, sizeof icon_manifest) &&
                 catalog_tag_ok(icon->tag, &wire, &bytes, 1) ? ICON_READY : ICON_MISSING;
    return 1;
}

static void draw_center_icon(void)
{
    if (icon_state != ICON_READY) {
        const char *label = icon_pending() ? "Loading cover" : "No cover";
        draw_text_box(20, 105, 200, &FONT_S, label, RGB(143, 174, 179), 1);
        return;
    }
    const unsigned slice = 16;
    const unsigned x = (240 - NB_ICON_SIDE) / 2;
    for (unsigned y = 0; y < NB_ICON_SIDE; y += slice) {
        cv_begin(NB_ICON_SIDE, slice, NB_MENU_BG);
        const uint8_t *src = &icon->pixels[y * NB_ICON_SIDE / 2];
        for (unsigned i = 0; i < slice * NB_ICON_SIDE / 2; ++i) {
            cv_px[i * 2] = swap16(icon->palette[src[i] >> 4]);
            cv_px[i * 2 + 1] = swap16(icon->palette[src[i] & 15]);
        }
        cv_blit(x, 47 + y);
    }
}

static void draw_heading(const char *title)
{
    lcd_fill(0, 0, 240, 240, NB_MENU_BG);
    draw_text_box(16, 18, 208, &FONT_S, title, NB_MENU_ACCENT, 0);
}

static void draw_row(unsigned row, const char *title, int selected)
{
    cv_begin(208, 16, selected ? RGB(31, 64, 68) : NB_MENU_BG);
    cv_text(12, 2, &FONT_S, title, C_WHITE);
    cv_blit(16, 50 + row * 22);
}

enum { CHOOSE_FIRMWARE, CHOOSE_SETTING, CHOOSE_RESTART };

static void draw_footer(unsigned action)
{
    for (unsigned i = CHOOSE_SETTING; i <= CHOOSE_RESTART; ++i) {
        cv_begin(104, 16, i == action ? RGB(31, 64, 68) : NB_MENU_BG);
        cv_text(24, 2, &FONT_S, i == CHOOSE_SETTING ? "Setting" : "Restart", NB_MENU_ACCENT);
        cv_blit(16 + (i - CHOOSE_SETTING) * 104, 221);
    }
}

static void draw_menu(unsigned count, unsigned selected, const char *status, int icons, unsigned action)
{
    draw_heading("FIRMWARE");
    unsigned first = selected / NB_CATALOG_PAGE_ROWS * NB_CATALOG_PAGE_ROWS;
    if (!count) {
        draw_row(0, "Retry", action == CHOOSE_FIRMWARE);
        message(status ? status : "No firmware");
    } else if (icons) {
        const struct nb_catalog_row *row = &catalog_rows[selected - first];
        icon_select(row);
        draw_center_icon();
        message(status ? status : row->title);
    } else {
        for (unsigned i = first; i < count && i < first + NB_CATALOG_PAGE_ROWS; ++i)
            draw_row(i - first, catalog_rows[i - first].title, i == selected && action == CHOOSE_FIRMWARE);
        if (count > NB_CATALOG_PAGE_ROWS) {
            lcd_fill(232, 50, 2, 126, RGB(31, 64, 68));
            lcd_fill(232, 50 + 116 * selected / (count - 1), 2, 10, NB_MENU_ACCENT);
        }
        if (status) message(status);
    }
    draw_footer(action);
    lcd_sync();
}

static int menu_step(void)
{
    return fm1_enc_take(ENC_SELECT) + fm1_enc_take(ENC_PRESETS);
}

static unsigned pick_wifi_action(const char *status)
{
    unsigned selected = 0;
    uint32_t previous = fm1_in.buttons;
    for (;;) {
        draw_heading("WI-FI");
        draw_row(0, "Connect", !selected);
        draw_row(1, "Back", selected);
        message(status ? status : transport_ready() ? "Connected" : "Disconnected");
        lcd_sync();
        for (;;) {
            platform_poll();
            transport_poll();
            uint32_t now = fm1_in.buttons;
            uint32_t pressed = now & ~previous;
            previous = now;
            if (pressed & (1u << BTN_HOME)) {
                while (fm1_in.buttons & (1u << BTN_HOME)) platform_poll();
                return 1;
            }
            int step = menu_step();
            if (step) {
                selected = step > 0;
                break;
            }
            if (pressed & (1u << BTN_SEL)) return selected;
        }
    }
}

static void wifi_setting(void)
{
    const char *status = 0;
    while (pick_wifi_action(status) == 0) {
        if (transport_ready()) transport_close();
        status = ensure_transport() ? 0 : "Connection failed";
    }
}

#ifdef NETBOOT_SHARED_NOR
static int boot_manager_requested(void)
{
    const uint32_t keys = (1u << BTN_HOME) | (1u << BTN_EDIT);
    /* Timer 5 scans the matrix. Give the debouncer a full startup window. */
    uint32_t start = fm1_ms;
    while (fm1_ms - start < 30u) platform_poll();
    if ((fm1_in.buttons & keys) != keys) return 0;
    draw_heading("FIRMWARE");
    lcd_sync();
    while (fm1_in.buttons & keys) platform_poll();
    return 1;
}
#endif

static void app_main(void)
{
    unsigned count = 0, selected = 0, action = CHOOSE_FIRMWARE;
    const char *status = 0;
    int refresh = 1;
#ifdef NETBOOT_SHARED_NOR
    int local_menu = 0;
    int manager = boot_manager_requested();
    if (!manager && network_record_ok()) {
        /* Snapshot before install_slot can invalidate the previous flash record. */
        struct nb_catalog_row row = network_record()->row;
        char object[sizeof row.object + 1u] = {0};
        memcpy(object, row.object, sizeof row.object);
        uint32_t entry;
        status = ensure_transport() ? load_ram(object, row.manifest_sha, &entry, row.title)
                                    : "Network unavailable";
        if (!status) {
            transport_close();
            jump_to_ram(entry, 0);
        }
        refresh = 0;
        draw_menu(0, 0, status, 0, CHOOSE_FIRMWARE);
    } else if (!manager && local_record_ok()) {
        uint32_t entry;
        status = load_local(&entry);
        if (!status) jump_to_ram(entry, 0);
        local_menu = 1; /* Keep a damaged installation recoverable while offline. */
    }
#endif
#ifdef NETBOOT_USB_TEST
    int icons = 0; /* The USB replay fixture serves catalog and image requests only. */
#else
    int icons = 1;
#endif
    uint32_t previous = fm1_in.buttons;
    for (;;) {
        if (refresh) {
            draw_heading("FIRMWARE");
            draw_footer(CHOOSE_FIRMWARE);
#ifdef NETBOOT_SHARED_NOR
            if (!local_menu) {
                status = fetch_catalog();
                if (status && local_record_ok()) local_menu = 1;
            }
            if (local_menu) {
                memset(catalog_rows, 0, sizeof catalog_rows);
                memcpy(catalog_rows[0].title, local_record()->title, sizeof catalog_rows[0].title);
                memcpy(catalog_rows[1].title, "Kura library", 13);
                catalog_count = 2;
                if (!status) status = "Installed on FM-1";
                icons = 0;
            }
#else
            status = fetch_catalog();
#endif
            selected = 0;
            action = (fm1_in.buttons & (1u << BTN_HOME)) ? CHOOSE_SETTING : CHOOSE_FIRMWARE;
            count = catalog_count; /* fetch_catalog resets the count on entry */
#ifdef NETBOOT_SHARED_NOR
            if (!local_menu && status) count = 0;
#else
            if (status) count = 0;
#endif
            refresh = 0;
            previous = fm1_in.buttons;
            draw_menu(count, selected, status, icons, action);
        }
        platform_poll();
        transport_poll();
        if (icons && icon_poll()) draw_menu(count, selected, status, icons, action);
        uint32_t now = fm1_in.buttons;
        uint32_t pressed = now & ~previous;
        previous = now;
        int section_step = fm1_enc_take(ENC_PRESETS);
        int step = fm1_enc_take(ENC_SELECT);
        if (section_step) {
            action = (action + (section_step > 0 ? 1u : 2u)) % 3u;
            draw_menu(count, selected, status, icons, action);
            continue;
        }
        if (pressed & (1u << BTN_HOME)) {
            action = action == CHOOSE_FIRMWARE ? CHOOSE_SETTING : CHOOSE_FIRMWARE;
            draw_menu(count, selected, status, icons, action);
            continue;
        }
        if (action != CHOOSE_FIRMWARE) {
            if (step) {
                action = step > 0 ? CHOOSE_RESTART : action - 1;
                draw_menu(count, selected, status, icons, action);
            } else if (pressed & (1u << BTN_SEL)) {
                if (action == CHOOSE_RESTART) fm1_reboot();
                icon_cancel();
                icon_state = ICON_NONE;
                wifi_setting();
#ifdef NETBOOT_SHARED_NOR
                local_menu = 0;
                icons = 1;
#endif
                refresh = 1;
            }
            continue;
        }
        if (count && (pressed & (1u << BTN_EDIT))
#ifdef NETBOOT_SHARED_NOR
            && !local_menu
#endif
        ) {
            icons = !icons;
            if (!icons) icon_cancel();
            draw_menu(count, selected, status, icons, action);
        }
        if (step) {
            int at = (int)selected + step;
            unsigned next = at > 0 ? (unsigned)at : 0;
            if (next >= (count ? count : 1)) {
                action = CHOOSE_SETTING;
                draw_menu(count, selected, status, icons, action);
                continue;
            }
            if (next != selected) {
                unsigned page = next / NB_CATALOG_PAGE_ROWS;
                int page_change = page != selected / NB_CATALOG_PAGE_ROWS;
                if (page_change) icon_cancel();
                if (page_change && legacy_catalog != LEGACY_CACHED) message("Loading page");
                status = page_change ? fetch_page(page) : 0;
                if (!status) selected = next;
                if (page_change && (fm1_in.buttons & (1u << BTN_HOME))) status = "Canceled";
                draw_menu(count, selected, status, icons, action);
                if (page_change) {
                    previous = fm1_in.buttons;
                    continue;
                }
            }
        }
        if (pressed & (1u << BTN_SEL)) {
#ifdef NETBOOT_SHARED_NOR
            if (local_menu) {
                if (selected) {
                    local_menu = 0;
                    icons = 1;
                    refresh = 1;
                } else {
                    uint32_t entry;
                    status = load_local(&entry);
                    if (!status) jump_to_ram(entry, 1);
                    draw_menu(count, selected, status, icons, action);
                }
                continue;
            }
#endif
            if (!count) {
                refresh = 1;
                continue;
            }
            icon_cancel();
            icon_state = ICON_NONE;
            const struct nb_catalog_row *row = &catalog_rows[selected % NB_CATALOG_PAGE_ROWS];
            char object[sizeof row->object + 1u] = {0};
            memcpy(object, row->object, sizeof object - 1u);
#ifdef NETBOOT_NATIVE_INSTALLER
            message("SEL: install  HOME: cancel");
            uint32_t buttons = fm1_in.buttons;
            for (;;) {
                platform_poll(); transport_poll();
                uint32_t next = fm1_in.buttons;
                uint32_t edge = next & ~buttons;
                buttons = next;
                if (edge & (1u << BTN_HOME)) { status = "Canceled"; break; }
                if (edge & (1u << BTN_SEL)) {
                    status = ensure_transport() ? ni_install(object, row->manifest_sha) : "Network unavailable";
                    if (!status) { transport_close(); fm1_reboot(); }
                    break;
                }
            }
#else
            size_t title_length = 0;
            while (title_length < sizeof row->title && row->title[title_length]) ++title_length;
            if (title_length >= 6 && !memcmp(row->title + title_length - 6, " [NOR]", 6)) {
#ifdef NETBOOT_SIM_LIBRARY
                memcpy(nb_local_emu.tx, row->manifest_sha, 32);
                __asm__ volatile("" ::: "memory");
                nb_local_emu.tx_bytes = 0x46575343u; /* FWSC */
#else
                status = "NOR: install via USB";
                draw_menu(count, selected, status, icons, action);
#endif
                continue;
            }
            uint32_t entry;
            status = ensure_transport() ? load_ram(object, row->manifest_sha, &entry, row->title)
                                        : "Network unavailable";
            if (fm1_in.buttons & (1u << BTN_HOME)) status = "Canceled";
            if (!status) {
                transport_close();
                jump_to_ram(entry, 1);
            }
#endif
            previous = fm1_in.buttons;
            draw_menu(count, selected, status, icons, action);
        }
    }
}
#else
static void app_main(void)
{
    message("SEL: boot from Kura");
    int down = 0;
    for (;;) {
        platform_poll();
        int sel = (fm1_in.buttons & (1u << BTN_SEL)) != 0;
        if (sel && !down) {
            uint32_t entry;
            message("Connecting to Kura");
            const char *error = "Network unavailable";
            if (transport_open()) error = load_ram(nb_object, nb_manifest_sha, &entry, 0);
            transport_close();
            if (fm1_in.buttons & (1u << BTN_HOME)) message("Canceled. SEL: retry");
            else if (error) message(error);
            else jump_to_ram(entry, 1);
        }
        down = sel;
    }
}
#endif
