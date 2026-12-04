// SPDX-License-Identifier: GPL-3.0-only
/* Included by the shared-slot launcher after the object transport and SHA helpers. */
struct nb_extent { uint32_t offset, size; uint8_t sha[32]; };
struct nb_extent_table { uint8_t ram_sha[32]; struct nb_extent parts[NB_SLOT_PARTS]; };
_Static_assert(sizeof(struct nb_extent) == 40, "KRB2 extent format");

static struct nb_extent_table slot_table; /* Last authenticated KRB2 manifest. */

static void enc_lines(uint8_t *bytes, uint32_t offset, uint32_t count, uint16_t key)
{
    for (uint32_t i = 0; i < count; i += 32) {
        uint16_t state = key ^ ((offset + i - 0x4000u) >> 2);
        for (unsigned j = 0; j < 32; ++j) {
            bytes[i + j] ^= (uint8_t)state;
            state = (state << 1) ^ ((state & 0x8000u) ? 0x1021u : 0u);
        }
    }
}

static const char *nor_ready(void)
{
    if (nb_spl[1] != 0x4000u || nb_spl[2] != 0x02000000u)
        return "Unsupported NOR mapping";
    uint16_t key = (uint16_t)nb_spl[3];
    uint8_t probe[32];
    uint32_t irq = irq_save();
    uint32_t id = FL_FAR(fl_jedec_ram)();
    irq_restore(irq);
    if (!FL_JEDEC_OK(id) || st_read(0x4120u, probe, sizeof probe)) return "Unsupported NOR chip";
    enc_lines(probe, 0x4120u, sizeof probe, key);
    if (memcmp(probe, fm1_xip_ptr(0x4120u), sizeof probe)) return "NOR key mismatch";
    fl_plain_window_init();
    return 0;
}

/* The record is committed only after the stored payload has passed readback. */
struct nb_local_record {
    char magic[4], title[24];
    struct nb_header image;
    struct nb_extent parts[NB_SLOT_PARTS];
    uint8_t tag[32];
};

static const struct nb_local_record *local_record(void)
{
    return (const struct nb_local_record *)fm1_xip_ptr(NB_LOCAL_RECORD);
}

/* Extents are sorted, sector-aligned and disjoint. Store the RAM payload in the gaps. */
static uint32_t slot_remaining(const struct nb_extent *parts, unsigned count)
{
    uint32_t last = NB_SLOT_LO, space = 0;
    if (count > NB_SLOT_PARTS) return 0;
    for (unsigned i = 0; i < count; ++i) {
        const struct nb_extent *p = &parts[i];
        if (p->offset < last || !p->size || ((p->offset | p->size) & (NB_SECTOR - 1u)) ||
            !FL_IN(p->offset, p->size, NB_SLOT_LO, NB_SLOT_HI)) return 0;
        space += p->offset - last;
        last = p->offset + p->size;
    }
    return space + NB_SLOT_HI - last;
}

static int local_record_ok(void)
{
    const struct nb_local_record *r = local_record();
    if (memcmp(r->magic, "NBL1", 4) || r->title[23] || memcmp(r->image.magic, r->image.reserved[0] ? "KRB2" : "KRB1", 4))
        return 0;
    const struct nb_header *h = &r->image;
    if (h->board != NB_BOARD_FM1 || h->abi != NB_ABI_FELUCCA || h->reserved[1] ||
        h->entry != h->load || h->load < NB_LOAD_MIN || h->load >= NB_RAM_END ||
        ((h->load | h->bytes) & 3u) || h->bytes < 32 || h->bytes > NB_RAM_END - h->load ||
        h->bytes > slot_remaining(r->parts, h->reserved[0])) return 0;
    uint8_t tag[32];
    kura_hmac(nb_catalog_key, (const uint8_t *)r, sizeof *r - sizeof tag, tag);
    return !memcmp(tag, r->tag, sizeof tag);
}

/* A network-only selection shares the commit sector with the offline record. */
struct nb_network_record {
    char magic[4];
    struct nb_catalog_row row;
    uint8_t tag[32];
};

static const struct nb_network_record *network_record(void)
{
    return (const void *)local_record();
}

static int network_record_ok(void)
{
    const struct nb_network_record *r = network_record();
    if (memcmp(r->magic, "NBN1", 4)) return 0;
    uint8_t tag[32];
    kura_hmac(nb_catalog_key, (const uint8_t *)r, sizeof *r - sizeof tag, tag);
    return !memcmp(tag, r->tag, sizeof tag);
}

static int invalidate_local(void)
{
    uint32_t took;
    return (!memcmp(local_record()->magic, "NBL1", 4) || !memcmp(network_record()->magic, "NBN1", 4)) &&
           fl_erase4k(NB_LOCAL_RECORD, &took);
}

/* Keep the verified RAM image intact. Flash page programming runs with XIP suspended. */
static int store_local_bytes(uint32_t off, const uint8_t *src, uint32_t size)
{
    uint8_t page[256];
    for (uint32_t n = 0; n < size; n += sizeof page) {
        uint32_t used = size - n > sizeof page ? sizeof page : size - n;
        memset(page, 0xff, sizeof page);
        memcpy(page, src + n, used);
        enc_lines(page, off + n, sizeof page, (uint16_t)nb_spl[3]);
        if (fl_write(off + n, page, sizeof page)) return -1;
    }
    return 0;
}

/* Compare/program or restore the same deterministic sequence of free sectors. */
static const char *local_payload(const struct nb_local_record *r, uint8_t *ram, int install)
{
    uint32_t copied = 0, at = NB_SLOT_LO;
    for (unsigned i = 0; i <= r->image.reserved[0]; ++i) {
        uint32_t limit = i == r->image.reserved[0] ? NB_SLOT_HI : r->parts[i].offset;
        for (; at < limit && copied < r->image.bytes; at += NB_SECTOR) {
            uint32_t n = r->image.bytes - copied;
            if (n > NB_SECTOR) n = NB_SECTOR;
            const uint8_t *mapped = fm1_xip_ptr(at);
            if (!install) memcpy(ram + copied, mapped, n);
            else if (memcmp(mapped, ram + copied, n)) {
                uint32_t took;
                if (fl_erase4k(at, &took) || store_local_bytes(at, ram + copied, n) ||
                    memcmp(mapped, ram + copied, n)) return "NOR write failed";
            }
            copied += n;
            fm1_wdt_feed();
            if (install) {
                platform_poll();
                if (fm1_in.buttons & (1u << BTN_HOME)) return "Canceled";
            }
        }
        if (i < r->image.reserved[0]) at = r->parts[i].offset + r->parts[i].size;
    }
    return copied == r->image.bytes ? 0 : "Local slot too small";
}

static const char *remember_network(const struct nb_catalog_row *row)
{
    struct nb_network_record r = { .magic = "NBN1", .row = *row };
    kura_hmac(nb_catalog_key, (const uint8_t *)&r, sizeof r - sizeof r.tag, r.tag);
    if (!memcmp(network_record(), &r, sizeof r)) return 0;
    uint32_t took;
    if (fl_erase4k(NB_LOCAL_RECORD, &took) ||
        store_local_bytes(NB_LOCAL_RECORD, (const uint8_t *)&r, sizeof r) ||
        memcmp(network_record(), &r, sizeof r)) return "Install record failed";
    return 0;
}

static const char *install_local(const struct nb_header *h, const char *title, uint8_t *ram)
{
    unsigned count = h->reserved[0];

    const char *error = count ? 0 : nor_ready(); /* KRB2 already checked the mapping */
    if (error) return error;
    struct nb_local_record r = {0};
    memcpy(r.parts, slot_table.parts, count * sizeof r.parts[0]);
    memcpy(r.magic, "NBL1", 4);
    memcpy(r.title, title, sizeof r.title);
    r.image = *h;
    kura_hmac(nb_catalog_key, (const uint8_t *)&r, sizeof r - sizeof r.tag, r.tag);
    int same = !memcmp(local_record(), &r, sizeof r);
    message("Installing on FM-1");
    if (!same) {
        uint32_t took;
        if (fl_erase4k(NB_LOCAL_RECORD, &took)) return "Install record failed";
    }
    error = local_payload(&r, ram, 1);
    if (error || same) return error;
    if (store_local_bytes(NB_LOCAL_RECORD, (const uint8_t *)&r, sizeof r) || !local_record_ok())
        return "Install record failed";
    return 0;
}

static const char *load_local(uint32_t *entry)
{
    if (!local_record_ok()) return "Invalid installation";
    const struct nb_header *h = &local_record()->image;
    uint8_t *ram = (void *)(uintptr_t)h->load;
    const struct nb_local_record *r = local_record();
    for (unsigned i = 0; i < h->reserved[0]; ++i)
        if (!verify_sha(r->parts[i].sha, fm1_xip_ptr(r->parts[i].offset), r->parts[i].size))
            return "Invalid local XIP";
    const char *error = local_payload(r, ram, 0);
    if (error) return error;
    if (!verify_sha(h->digest, ram, h->bytes) || memcmp(ram, "\x04\x81\x80\x00", 4))
        return "Invalid installation";
    *entry = h->entry;
    return 0;
}

static const char *install_slot(const char *object, kura_object_info info, struct nb_header *h, uint32_t *ram_at)
{
    uint32_t count = h->reserved[0];
    if (!count || count > NB_SLOT_PARTS) return "Invalid NOR manifest";
    uint32_t size = 32 + count * sizeof(struct nb_extent);
    if (kura_object_read(&client, object, info, sizeof *h, &slot_table, size) != KURA_OBJECT_PENDING ||
        !wait_object() || !verify_sha(h->digest, (const uint8_t *)&slot_table, size)) return "Invalid NOR manifest";
    *ram_at = sizeof *h + size;
    uint32_t data_at = *ram_at + h->bytes, end = data_at, last = NB_SLOT_LO;
    for (unsigned i = 0; i < count; ++i) {
        const struct nb_extent *p = &slot_table.parts[i];
        if (!p->size || ((p->offset | p->size) & (NB_SECTOR-1)) || p->offset < last ||
            !FL_RANGE_OK(p->offset, p->size) || p->size > NB_RAM_END - NB_LOAD_MIN) return "Invalid NOR range";
        end += p->size;
        last = p->offset + p->size;
    }
    if (end != info.bytes) return "Invalid NOR size";
    const char *error = nor_ready();
    if (error) return error;
    uint16_t key = (uint16_t)nb_spl[3];
    uint8_t *scratch = (void *)(uintptr_t)NB_LOAD_MIN;
    if (legacy_catalog == LEGACY_CACHED) legacy_catalog = LEGACY_STALE;
    for (unsigned i = 0; i < count; ++i) {
        const struct nb_extent *p = &slot_table.parts[i];
        const uint8_t *mapped = fm1_xip_ptr(p->offset);
        if (!verify_sha(p->sha, mapped, p->size)) {
            message("Loading NOR from Kura");
            if (kura_object_read(&client, object, info, data_at, scratch, p->size) != KURA_OBJECT_PENDING ||
                !wait_object() || !verify_sha(p->sha, scratch, p->size)) return "NOR download failed";
            if (invalidate_local()) return "Install record failed";
            message("Updating NOR");
            for (uint32_t k = 0; k < p->size; k += NB_SECTOR) {
                if (memcmp(mapped + k, scratch + k, NB_SECTOR)) {
                    uint32_t took;
                    enc_lines(scratch + k, p->offset + k, NB_SECTOR, key);
                    if (fl_erase4k(p->offset + k, &took) || fl_write(p->offset + k, scratch + k, NB_SECTOR))
                        return "NOR write failed";
                }
                platform_poll();
                fm1_wdt_feed();
                if (fm1_in.buttons & (1u << BTN_HOME)) return "Canceled";
            }
            if (!verify_sha(p->sha, mapped, p->size)) return "NOR readback failed";
        }
        data_at += p->size;
    }
    memcpy(h->digest, slot_table.ram_sha, 32);
    return 0;
}
