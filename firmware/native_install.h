// SPDX-License-Identifier: GPL-3.0-only
/* Runs entirely from SRAM. The USB loader supplies the SHA-256 of the full
 * verified backup and the device key reported by m-bootloader for this session. */
struct ni_header {
    char magic[4];
    uint32_t board, start, size, key, flags;
    uint8_t table_sha[32], reserved[8];
};
_Static_assert(sizeof(struct ni_header) == 64, "KNI1 header");

/* Scratch between the icon buffer and the installer linked at 0x01c30000. */
#define NI_FIRST 0x4000u
#define NI_LIMIT 0xff000u
#define NI_SECTOR 4096u
static uint8_t *const ni_hashes = (void *)0x01c14000u;
static uint8_t *const ni_block = (void *)0x01c16000u;
static uint8_t *const ni_actual = (void *)0x01c17000u;
_Static_assert((NI_LIMIT - NI_FIRST) / NI_SECTOR * 32 <= 0x2000, "digest table");
static unsigned ni_started;
static uint8_t ni_retry_sha[32];

static int ni_read(const char *object, kura_object_info info, uint32_t off, void *buf, unsigned n)
{
    return kura_object_read(&client, object, info, off, buf, n) == KURA_OBJECT_PENDING && wait_object();
}

static int ni_backup_matches(void)
{
    struct bt_sha256 hash;
    uint8_t digest[32];
    bt_sha256_init(&hash);
    for (uint32_t off = 0; off < 0x100000u; off += NI_SECTOR) {
        if (st_read(off, ni_actual, NI_SECTOR)) return 0;
        bt_sha256_add(&hash, ni_actual, NI_SECTOR);
        platform_poll();
        transport_poll();
    }
    bt_sha256_done(&hash, digest);
    return !memcmp(digest, nb_backup_sha, 32);
}

/* Shared layout for the resident offset and the declared persistent regions. */
#define NI_GATE 0x85000u
#define NI_GATE_END 0x92000u
#define NI_GROUP_END 0x93000u
#define NI_RECORD 0x92f00u
struct ni_record { char magic[4]; uint8_t mask[64]; uint32_t crc; };
static struct ni_record ni_record;
struct ni_jlfs {
    uint16_t crc, data_crc;
    uint32_t addr, len;
    uint8_t attr, reserved;
    uint16_t index;
    char name[16];
};
_Static_assert(sizeof(struct ni_jlfs) == 32, "JLFS record");

static uint16_t ni_xmodem(uint16_t state)
{
    return (uint16_t)((state << 1) ^ (state & 0x8000u ? 0x1021u : 0));
}

static void ni_decode(uint8_t *plain, const uint8_t *raw, unsigned relative)
{
    uint16_t seed = (uint16_t)(nb_device_key ^ (relative >> 2));
    for (unsigned i = 0; i < 32; ++i) {
        plain[i] = raw[i] ^ (uint8_t)seed;
        seed = ni_xmodem(seed);
    }
}

static int ni_name(const struct ni_jlfs *record, const char *name, unsigned len)
{
    return !memcmp(record->name, name, len) && !record->name[len];
}

static int ni_decode_record(struct ni_jlfs *record, unsigned offset)
{
    uint8_t *bytes = (uint8_t *)record;
    ni_decode(bytes, ni_block + offset, offset);
    uint16_t crc = 0;
    for (unsigned i = 2; i < sizeof *record; ++i) {
        crc ^= (uint16_t)(bytes[i] << 8);
        for (unsigned bit = 0; bit < 8; ++bit) crc = ni_xmodem(crc);
    }
    return crc == record->crc;
}

static int ni_directory_ok(void)
{
    struct ni_jlfs entry;
    if (!ni_decode_record(&entry, 0) || entry.attr != 0x83 ||
        !ni_name(&entry, "app_area_head", 13) || entry.addr != 0x02000120 ||
        entry.len != 0x8e25b) return 0;
    if (!ni_decode_record(&entry, 32) || entry.attr != 0x82 ||
        !ni_name(&entry, "app.bin", 7) || entry.addr != 0x120 ||
        entry.len != 0x8dfbc) return 0;
    static const struct {
        char name[5];
        uint8_t len, attr;
        uint32_t offset, size;
    } regions[] = {
        {"VM", 2, 0x12, 0x93000, 0x56000},
        {"PRCT", 4, 0x92, 0, 0x93000},
        {"BTIF", 4, 0x92, 0xe9000, 0x1000},
        {"USR", 3, 0x92, 0xea000, 0x12000},
    };
    unsigned found = 0;
    for (unsigned offset = 64; offset < 0x120 && ni_decode_record(&entry, offset); offset += 32) {
        if (entry.attr == 0x82) {
            if (entry.addr < 0x8e0dc || entry.addr > 0x8e25b ||
                entry.len > 0x8e25b - entry.addr) return 0;
            continue;
        }
        unsigned match = 0;
        for (unsigned i = 0; i < sizeof regions / sizeof regions[0]; ++i) {
            if (ni_name(&entry, regions[i].name, regions[i].len) &&
                entry.attr == regions[i].attr && entry.addr == regions[i].offset &&
                entry.len == regions[i].size) match = 1u << i;
        }
        if (!match || (found & match)) return 0;
        found |= match;
    }
    return found == 15;
}

static int ni_erased(const uint8_t *bytes, unsigned count)
{
    while (count--) if (*bytes++ != 0xff) return 0;
    return 1;
}

static int ni_resident_input_ok(unsigned physical)
{
    if (physical == NI_FIRST) return ni_directory_ok();
    if (physical == (NI_RECORD & ~(NI_SECTOR - 1u)))
        return ni_erased(ni_block + NI_RECORD % NI_SECTOR, sizeof ni_record);
    if (physical < NI_GATE || physical >= NI_GATE_END) return 1;
    uint8_t bytes[32];
    for (unsigned i = 0; i < NI_SECTOR; i += sizeof bytes) {
        ni_decode(bytes, ni_block + i, physical - NI_FIRST + i);
        if (!ni_erased(bytes, sizeof bytes)) return 0;
    }
    return 1;
}

static void ni_overlay(uint32_t off)
{
    if (off == NI_FIRST)
        for (unsigned i=0; i<sizeof ni_record.mask; ++i) ni_block[i] ^= ni_record.mask[i];
    if (off == (NI_RECORD & ~(NI_SECTOR-1u)))
        memcpy(ni_block + NI_RECORD % NI_SECTOR, &ni_record, sizeof ni_record);
}

static int ni_program(uint32_t off, int erased)
{
    uint32_t took;
    if (!erased && fl_erase4k(off, &took)) return 0;
    for (unsigned pos = 0; pos < NI_SECTOR; pos += 256) {
        if (fl_write(off + pos, ni_block + pos, 256)) return 0;
    }
    return !st_read(off, ni_actual, NI_SECTOR) && !memcmp(ni_actual, ni_block, NI_SECTOR);
}

#ifdef NETBOOT_SEALED_INSTALLER
#include "sealed_install.h"
#else
static const char *ni_install(const char *object, const uint8_t manifest_sha[32])
{
    extern char _start[];
    const int resident = (nb_device_key & 0x10000u) != 0;
    /* The resident path is provisioned only after a verified full USB
     * backup. All supported targets retain the same writable regions. */
    if (resident && !memcmp(nb_backup_sha, (const uint8_t[32]){0}, 32))
        return "Back up via USB first";
    if (resident && (st_read(NI_RECORD, &ni_record, sizeof ni_record) ||
        memcmp(ni_record.magic, "NGR1", 4) ||
        ni_record.crc != crc32((const uint8_t *)&ni_record, sizeof ni_record - 4))) return "Bad resident record";
    if ((uintptr_t)_start != 0x01c30000u) return "Installer must run in RAM";
    uint32_t irq = irq_save();
    uint32_t id = FL_FAR(fl_jedec_ram)();
    irq_restore(irq);
    if (!FL_JEDEC_OK(id)) return "Unsupported NOR";
    if (ni_started && memcmp(manifest_sha, ni_retry_sha, 32)) return "Retry same firmware";
    if (kura_object_stat(&client, object) != KURA_OBJECT_PENDING || !wait_object()) return "Image unavailable";
    kura_object_info info = client.info;
    struct ni_header h;
    if (!ni_read(object, info, 0, &h, sizeof h) || !verify_sha(manifest_sha, (uint8_t *)&h, sizeof h) ||
        memcmp(h.magic, "KNI1", 4) || h.board != 1 || h.start != NI_FIRST || h.key != (nb_device_key & 0xffffu) ||
        !h.size || h.size > NI_LIMIT - NI_FIRST || h.size % NI_SECTOR || h.flags ||
        memcmp(h.reserved, "\0\0\0\0\0\0\0", 8)) return "Wrong native image";
    if (resident && h.start+h.size != NI_GROUP_END) return "Wrong resident layout";
    uint32_t count = h.size / NI_SECTOR, body = sizeof h + count * 32;
    if (info.bytes != body + h.size || !ni_read(object, info, sizeof h, ni_hashes, count * 32) ||
        !verify_sha(h.table_sha, ni_hashes, count * 32)) return "Invalid sector table";
    message("Checking installation");
    int changed = 0;
    for (unsigned i = 0; i < count; ++i) {
        if (!ni_read(object, info, body + i * NI_SECTOR, ni_block, NI_SECTOR) ||
            !verify_sha(ni_hashes + i * 32, ni_block, NI_SECTOR)) return "Image check failed";
        if (st_read(NI_FIRST + i * NI_SECTOR, ni_actual, NI_SECTOR)) return "NOR read failed";
        uint32_t off = NI_FIRST + i * NI_SECTOR;
        if (resident && !ni_resident_input_ok(off)) return "No resident layout";
        if (resident && off >= NI_GATE && off < NI_GATE_END) continue;
        if (resident) ni_overlay(off);
        changed |= memcmp(ni_actual, ni_block, NI_SECTOR) != 0;
    }
    if (!changed) return 0;
    if (!ni_started) {
        if (!resident) {
            message("Checking FM-1 backup");
            if (!ni_backup_matches()) return "Back up via USB first";
        }
        memcpy(ni_retry_sha, manifest_sha, 32);
        ni_started = 1;
    }
    message("Installing on FM-1");
    uint32_t took;
    if (fl_erase4k(NI_FIRST, &took)) return "NOR erase failed";
    /* Invalidate the app header first and publish it last. A power failure
     * leaves the independent m-bootloader recovery path intact. */
    for (unsigned step = 1; step <= count; ++step) {
        unsigned i = step == count ? 0 : step;
        uint32_t off = NI_FIRST + i * NI_SECTOR;
        if (resident && off >= NI_GATE && off < NI_GATE_END) continue;
        if (!ni_read(object, info, body + i * NI_SECTOR, ni_block, NI_SECTOR) ||
            !verify_sha(ni_hashes + i * 32, ni_block, NI_SECTOR)) return "Retry installation";
        if (resident) ni_overlay(off);
        if (st_read(off, ni_actual, NI_SECTOR)) return "NOR read failed";
        if (memcmp(ni_actual, ni_block, NI_SECTOR) && !ni_program(off, i == 0)) return "NOR write failed";
        fm1_wdt_feed();
    }
    return 0;
}
#endif
