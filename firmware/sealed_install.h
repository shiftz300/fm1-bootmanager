/* SPDX-License-Identifier: GPL-3.0-only */
#include "wifi/wifi_crypto.h"

#define NI_BACKUP_CHUNK 0x10000u
#define NI_BYTES 0x100000u
#define NI_BACKUP_PARTS (NI_BYTES / NI_BACKUP_CHUNK)
#define NI_PAIR_BYTES 220u
#define NI_CATALOG "fm1-sealed"

static uint8_t *const ni_backup_buffer = (void *)0x01c40000u;
static char ni_backup_name[32];

struct ni_sealed_header {
    struct ni_header base;
    uint8_t nonce[12];
    uint32_t pair_offset; /* Relative to the payload, before JLFS encryption. */
};
_Static_assert(sizeof(struct ni_sealed_header) == 80, "KNI2 header");

struct ni_backup_manifest {
    uint8_t magic[4], nonce[12];
    uint32_t bytes, chunk, key;
    uint8_t chunks[NI_BACKUP_PARTS][32];
    uint8_t tag[32];
};
_Static_assert(sizeof(struct ni_backup_manifest) == 572, "KNB1 manifest");

static const uint8_t ni_image_label[] = "FM1 native image encryption v1";
static const uint8_t ni_backup_label[] = "FM1 NOR backup encryption v1";
static const uint8_t ni_backup_tag_label[] = "FM1 NOR backup authentication v1";

static void ni_counter_xor(const uint8_t key[16], const uint8_t nonce[12], uint32_t offset,
                           uint8_t *bytes, unsigned length)
{
    uint8_t counter[16], stream[16];
    memcpy(counter, nonce, 12);
    for (uint32_t block = offset / 16u; length; ++block) {
        counter[12] = (uint8_t)(block >> 24);
        counter[13] = (uint8_t)(block >> 16);
        counter[14] = (uint8_t)(block >> 8);
        counter[15] = (uint8_t)block;
        wc_aes128_encrypt(key, counter, stream);
        for (unsigned i = 0; i < 16u; ++i) bytes[i] ^= stream[i];
        bytes += 16;
        length -= 16;
        if (!(block & 63u)) platform_poll();
    }
}

static void ni_backup_nonce(uint8_t nonce[12])
{
#if defined(NETBOOT_LOCAL_EMU) || defined(NETBOOT_USB_TEST)
    /* Deterministic protocol fixture. Hardware images use the radio TRNG. */
    uint64_t first = client.id;
    uint32_t second = fm1_ms;
#else
    uint64_t first = kn_nonce();
    uint32_t second = (uint32_t)kn_nonce();
#endif
    memcpy(nonce, &first, sizeof first);
    memcpy(nonce + sizeof first, &second, sizeof second);
}

static int ni_publish(const char *name, const uint8_t *bytes, uint32_t count)
{
    return kura_object_replace(&client, name, 0, bytes, count) == KURA_OBJECT_PENDING &&
        wait_object() && client.info.bytes == count;
}

static int ni_save_backup(void)
{
    static const char hex[] = "0123456789abcdef";
    struct ni_backup_manifest backup = {.magic = {'K','N','B','1'}, .bytes = NI_BYTES,
        .chunk = NI_BACKUP_CHUNK, .key = nb_device_key & 0xffffu};
    ni_backup_nonce(backup.nonce);
    if (!memcmp(backup.nonce, (const uint8_t[12]){0}, sizeof backup.nonce)) return 0;
    memcpy(ni_backup_name, "fm1b-", 5);
    for (unsigned i = 0; i < sizeof backup.nonce; ++i) {
        ni_backup_name[5 + 2 * i] = hex[backup.nonce[i] >> 4];
        ni_backup_name[6 + 2 * i] = hex[backup.nonce[i] & 15u];
    }
    ni_backup_name[29] = '-';
    ni_backup_name[31] = 0;
    uint8_t key[32];
    kura_hmac(nb_catalog_key, ni_backup_label, sizeof ni_backup_label - 1, key);
    for (unsigned part = 0; part < NI_BACKUP_PARTS; ++part) {
        uint32_t offset = part * NI_BACKUP_CHUNK;
        for (unsigned pos = 0; pos < NI_BACKUP_CHUNK; pos += NI_SECTOR) {
            if (st_read(offset + pos, ni_backup_buffer + pos, NI_SECTOR)) return 0;
            platform_poll();
        }
        ni_counter_xor(key, backup.nonce, offset, ni_backup_buffer, NI_BACKUP_CHUNK);
        kura_sha256(ni_backup_buffer, NI_BACKUP_CHUNK, backup.chunks[part]);
        ni_backup_name[30] = hex[part];
        if (!ni_publish(ni_backup_name, ni_backup_buffer, NI_BACKUP_CHUNK)) return 0;
    }
    kura_hmac(nb_catalog_key, ni_backup_tag_label, sizeof ni_backup_tag_label - 1, key);
    kura_hmac(key, (const uint8_t *)&backup, sizeof backup - sizeof backup.tag, backup.tag);
    ni_backup_name[29] = 0;
    return ni_publish(ni_backup_name, (const uint8_t *)&backup, sizeof backup);
}

static int ni_get_sealed(const char *object, kura_object_info info,
                         const struct ni_sealed_header *h, const uint8_t key[16],
                         uint32_t body, unsigned sector)
{
    uint32_t offset = sector * NI_SECTOR;
    if (!ni_read(object, info, body + offset, ni_block, NI_SECTOR) ||
        !verify_sha(ni_hashes + sector * 32u, ni_block, NI_SECTOR)) return 0;
    ni_counter_xor(key, h->nonce, offset, ni_block, NI_SECTOR);
    return 1;
}

/* Read the embedded pairing from an authenticated payload. JLFS uses an
 * independent ENC seed for each 32-byte group of the application area. */
static void ni_copy_pair(uint8_t pair[NI_PAIR_BYTES], uint32_t at, uint32_t sector)
{
    uint32_t lo = at > sector ? at : sector;
    uint32_t hi = at + NI_PAIR_BYTES;
    if (hi > sector + NI_SECTOR) hi = sector + NI_SECTOR;
    for (uint32_t pos = lo & ~31u; lo < hi && pos < hi; pos += 32) {
        uint8_t bytes[32];
        ni_decode(bytes, ni_block + (pos - sector), pos);
        uint32_t a = lo > pos ? lo : pos, b = hi < pos + 32 ? hi : pos + 32;
        memcpy(pair + (a - at), bytes + (a - pos), b - a);
    }
}

static int ni_pair_ok(const uint8_t *pair)
{
    uint32_t key;
    memcpy(&key, pair + 184, sizeof key);
    if (memcmp(pair, "FM1-NATIVE-V1", 13) || pair[13] || pair[14] || pair[15] ||
        key != (nb_device_key & 0xffffu) ||
        memcmp(pair + 120, nb_object_key, 32) ||
        memcmp(pair + 152, nb_catalog_key, 32)) return 0;
#if !defined(NETBOOT_LOCAL_EMU) && !defined(NETBOOT_USB_TEST)
    uint32_t address;
    uint16_t port;
    memcpy(&address, pair + 16, sizeof address);
    memcpy(&port, pair + 20, sizeof port);
    if (address != NB_IP || port != NB_PORT ||
        memcmp(pair + 22, nb_ssid, 33) || memcmp(pair + 55, nb_password, 65)) return 0;
#endif
    return 1;
}

static const char *ni_install(const char *object, const uint8_t manifest_sha[32])
{
    extern char _start[];
    if ((uintptr_t)_start != 0x01c30000u) return "Installer must run in RAM";
    uint32_t irq = irq_save();
    uint32_t id = FL_FAR(fl_jedec_ram)();
    irq_restore(irq);
    if (!FL_JEDEC_OK(id)) return "Unsupported NOR";
    if (ni_started && memcmp(manifest_sha, ni_retry_sha, 32)) return "Retry same firmware";
    if (kura_object_stat(&client, object) != KURA_OBJECT_PENDING || !wait_object()) return "Image unavailable";
    kura_object_info info = client.info;
    struct ni_sealed_header h;
    if (!ni_read(object, info, 0, &h, sizeof h) ||
        !verify_sha(manifest_sha, (const uint8_t *)&h, sizeof h) ||
        memcmp(h.base.magic, "KNI2", 4) || h.base.board != 1 ||
        h.base.start != NI_FIRST || h.base.key != (nb_device_key & 0xffffu) ||
        h.base.size < NI_SECTOR || h.base.size > NI_LIMIT - NI_FIRST ||
        h.base.size % NI_SECTOR || h.base.flags ||
        memcmp(h.base.reserved, (const uint8_t[8]){0}, 8) ||
        h.pair_offset < 0x120 || h.pair_offset > h.base.size - NI_PAIR_BYTES)
        return "Wrong sealed image";
    unsigned count = h.base.size / NI_SECTOR, body = sizeof h + count * 32u;
    if (info.bytes != body + h.base.size ||
        !ni_read(object, info, sizeof h, ni_hashes, count * 32u) ||
        !verify_sha(h.base.table_sha, ni_hashes, count * 32u)) return "Invalid sector table";

    uint8_t key[32], pair[NI_PAIR_BYTES];
    kura_hmac(nb_catalog_key, ni_image_label, sizeof ni_image_label - 1, key);
    message("Checking installation");
    int changed = 0;
    for (unsigned i = 0; i < count; ++i) {
        if (!ni_get_sealed(object, info, &h, key, body, i)) return "Image check failed";
        if (i == 0) {
            struct ni_jlfs root;
            if (!ni_decode_record(&root, 0) || root.attr != 0x83 ||
                !ni_name(&root, "app_area_head", 13) || root.addr < 0x02000120u ||
                root.addr - 0x02000000u >= h.base.size || root.len > h.base.size)
                return "Wrong application entry";
        }
        ni_copy_pair(pair, h.pair_offset, i * NI_SECTOR);
        if (st_read(NI_FIRST + i * NI_SECTOR, ni_actual, NI_SECTOR)) return "NOR read failed";
        changed |= memcmp(ni_actual, ni_block, NI_SECTOR) != 0;
    }
    if (!ni_pair_ok(pair)) return "Pairing does not match";
    if (!changed) return 0;
    if (!ni_started) {
        message("Backing up NOR to Kura");
        if (!ni_save_backup()) return "Kura backup failed";
        memcpy(ni_retry_sha, manifest_sha, 32);
        ni_started = 1;
    }
    message("Installing on FM-1");
    uint32_t took;
    if (fl_erase4k(NI_FIRST, &took)) return "NOR erase failed";
    for (unsigned step = 1; step <= count; ++step) {
        unsigned i = step == count ? 0 : step;
        uint32_t off = NI_FIRST + i * NI_SECTOR;
        if (!ni_get_sealed(object, info, &h, key, body, i)) return "Retry installation";
        if (st_read(off, ni_actual, NI_SECTOR)) return "NOR read failed";
        if (memcmp(ni_actual, ni_block, NI_SECTOR) && !ni_program(off, i == 0))
            return "NOR write failed";
        fm1_wdt_feed();
    }
    return 0;
}
