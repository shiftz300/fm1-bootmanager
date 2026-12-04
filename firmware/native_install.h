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

/* Native resident group. All four verified releases put their last immutable
 * file below 0x93000 and use the same application and storage partitions. */
#define NI_GATE 0x85000u
#define NI_GATE_END 0x92000u
#define NI_GROUP_END 0x93000u
#define NI_RECORD 0x92f00u
struct ni_record { char magic[4]; uint8_t mask[64]; uint32_t crc; };
static struct ni_record ni_record;
static int ni_supported(const uint8_t sha[32])
{
    static const uint8_t releases[][32] = {
        {0xa4, 0xc8, 0x0c, 0x1f, 0x9b, 0xba, 0xaa, 0x75, 0x5b, 0x77, 0x3a, 0xa9, 0xca, 0x10, 0x9f, 0xda, 0x4c, 0xab, 0x24, 0x20, 0x0e, 0x82, 0xe5, 0x72, 0x59, 0xbb, 0xb1, 0xcb, 0xe9, 0x35, 0xc7, 0xee}, /* x0x */
        {0xee, 0xc7, 0x9f, 0x51, 0x4d, 0x68, 0x58, 0x22, 0xd6, 0x8a, 0x10, 0x5d, 0xde, 0x18, 0x1e, 0x02, 0x75, 0x69, 0x23, 0xe9, 0xf0, 0x0d, 0x71, 0xe1, 0x68, 0x69, 0x32, 0x4c, 0xbc, 0x82, 0x2a, 0xf5}, /* jangada */
        {0x3c, 0xba, 0x87, 0xae, 0xaf, 0x9c, 0x9c, 0xda, 0xf2, 0xca, 0x48, 0xef, 0x39, 0xe1, 0x42, 0xea, 0xf6, 0xe4, 0xdf, 0xd2, 0xf6, 0x25, 0xfe, 0xfb, 0x3f, 0xd5, 0x87, 0xef, 0x66, 0x2d, 0x24, 0x5e}, /* drumlab */
        {0x4c, 0xbb, 0xe9, 0xd9, 0xe4, 0x9f, 0xf7, 0xab, 0x40, 0x07, 0x3e, 0x55, 0xcf, 0xa8, 0x7e, 0x64, 0xa5, 0x7a, 0x15, 0x0f, 0xb2, 0x9a, 0x2b, 0x8e, 0xfc, 0xb4, 0x9b, 0xeb, 0x02, 0x34, 0xdb, 0x35}, /* frasil */
    };
    for (unsigned i=0; i<sizeof releases / sizeof releases[0]; ++i)
        if (!memcmp(sha,releases[i],32)) return 1;
    return 0;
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

static const char *ni_install(const char *object, const uint8_t manifest_sha[32])
{
    extern char _start[];
    const int resident = (nb_device_key & 0x10000u) != 0;
    /* The resident path is provisioned only after a verified full USB
     * backup. All supported targets retain the same writable regions. */
    if (resident && !memcmp(nb_backup_sha, (const uint8_t[32]){0}, 32))
        return "Back up via USB first";
    if (resident && !ni_supported(manifest_sha)) return "No resident layout";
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
