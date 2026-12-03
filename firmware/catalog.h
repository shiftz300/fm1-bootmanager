/* SPDX-License-Identifier: GPL-3.0-only */
#ifndef FM1_BOOTMANAGER_CATALOG_H
#define FM1_BOOTMANAGER_CATALOG_H
#include <stddef.h>
#include <stdint.h>

#define FB_DIRECTORY 0x02005000u
#define FB_IMAGE_MIN 0x02006000u
#define FB_IMAGE_END 0x0208D000u
#define FB_MAX_IMAGES 64u
#define FB_MAGIC 0x314C4246u      /* FBL1 */
#define FB_MAGIC_AUTO 0x324C4246u /* FBL2 */

struct fb_image {
    char name[24];
    uint32_t address, size, crc, icon;
};
struct fb_catalog {
    uint32_t magic, count, crc, autoboot;
    struct fb_image images[FB_MAX_IMAGES];
};

_Static_assert(sizeof(struct fb_image) == 40, "Catalog record layout");
_Static_assert(sizeof(struct fb_catalog) <= 4096, "Catalog must fit one sector");

static uint32_t fb_crc32(const void *data, uint32_t size)
{
    const uint8_t *p = data;
    uint32_t crc = ~0u;
    while (size--) {
        crc ^= *p++;
        for (unsigned i = 0; i < 8; i++)
            crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
    return ~crc;
}

/* Images are sorted by address, sector-aligned and disjoint. Validate offsets
 * before either the menu or the early boot path dereferences an image. */
static int fb_catalog_ok(const struct fb_catalog *c)
{
    if (c->count > FB_MAX_IMAGES) return 0;
    uint32_t row_bytes = c->count * sizeof c->images[0];
    if (c->magic == FB_MAGIC) {
        if (c->autoboot || fb_crc32(c->images, row_bytes) != c->crc) return 0;
    } else if (c->magic == FB_MAGIC_AUTO) {
        const uint8_t *policy = (const uint8_t *)c + offsetof(struct fb_catalog, autoboot);
        if (c->autoboot > c->count ||
            fb_crc32(policy, sizeof c->autoboot + row_bytes) != c->crc) return 0;
    } else return 0;
    uint32_t end = FB_IMAGE_MIN;
    for (unsigned i = 0; i < c->count; i++) {
        const struct fb_image *e = &c->images[i];
        if ((e->address & 4095u) || e->address < end || e->address >= FB_IMAGE_END ||
            e->size < 32 || (e->size & 3u) || e->size > FB_IMAGE_END - e->address ||
            e->icon > 3 || !e->name[0] || e->name[23]) return 0;
        for (unsigned j = 0; e->name[j]; j++)
            if ((unsigned char)e->name[j] < 32 || (unsigned char)e->name[j] > 126) return 0;
        end = e->address + e->size;
    }
    return 1;
}

#endif
