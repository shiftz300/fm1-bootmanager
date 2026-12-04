/* SPDX-License-Identifier: GPL-3.0-only */
#ifndef FM1_NETBOOT_LAYOUT_H
#define FM1_NETBOOT_LAYOUT_H
#include <stdint.h>

#define NB_SRAM_BASE 0x01C00000u
#define NB_LOAD_MIN  0x01C0F000u
#define NB_RAM_END   0x01C7FD50u
#define NB_HEADER_BYTES 64u
/* Physical NOR offsets. End before the SLOOP FM6/SYN user banks. */
#define NB_LOCAL_RECORD 0x13000u
#define NB_SLOT_LO 0x14000u
#define NB_SLOT_HI 0x78000u
#define NB_SLOT_PARTS 4u
#define NB_SECTOR 4096u
#define NB_BOARD_FM1 1u
#define NB_ABI_FELUCCA 1u
#define NB_CATALOG_HEADER 56u
#define NB_CATALOG_PAGE_ROWS 6u
#define NB_CATALOG_PAGE_BYTES 560u
#define NB_LEGACY_CATALOG_MAX 64u
#define NB_LEGACY_CATALOG_HEADER 8u
#define NB_CATALOG_ROW 88u
#define NB_CATALOG_TAG 32u
#define NB_ICON_SIDE 128u
#define NB_ICON_COLORS 16u
#define NB_ICON_KEY_BYTES 13u

struct nb_header {
    uint8_t magic[4];
    uint32_t board;
    uint32_t load;
    uint32_t entry;
    uint32_t bytes;
    uint32_t abi;
    uint8_t digest[32];
    uint32_t reserved[2];
};
_Static_assert(sizeof(struct nb_header) == NB_HEADER_BYTES, "Kura RAM image header");

struct nb_catalog_row {
    char title[24];
    char object[32];
    uint8_t manifest_sha[32];
};

struct nb_catalog_header {
    uint8_t magic[4];
    uint32_t count;
    uint8_t edition[16];
    uint8_t tag[NB_CATALOG_TAG];
};

struct nb_catalog_page {
    struct nb_catalog_row rows[NB_CATALOG_PAGE_ROWS];
    uint8_t tag[NB_CATALOG_TAG];
};

struct nb_legacy_catalog {
    uint8_t magic[4];
    uint16_t count;
    uint16_t reserved;
    struct nb_catalog_row rows[NB_LEGACY_CATALOG_MAX];
    uint8_t tail[NB_CATALOG_TAG];
};

/* Authenticated artwork for a single firmware manifest, stored as its own Kura object. */
struct nb_icon {
    uint8_t magic[4];
    uint8_t manifest_sha[32];
    uint16_t palette[NB_ICON_COLORS];
    uint8_t pixels[NB_ICON_SIDE * NB_ICON_SIDE / 2u];
    uint8_t tag[NB_CATALOG_TAG];
};

_Static_assert(sizeof(struct nb_icon) <= NB_RAM_END - NB_LOAD_MIN, "Artwork fits in staging SRAM");

_Static_assert(sizeof(struct nb_catalog_row) == NB_CATALOG_ROW, "Kura catalog row");
_Static_assert(sizeof(struct nb_catalog_header) == NB_CATALOG_HEADER, "Kura catalog header");
_Static_assert(sizeof(struct nb_catalog_page) == NB_CATALOG_PAGE_BYTES, "Kura catalog page");
_Static_assert(sizeof(struct nb_legacy_catalog) ==
               NB_LEGACY_CATALOG_HEADER + NB_LEGACY_CATALOG_MAX * NB_CATALOG_ROW + NB_CATALOG_TAG,
               "Legacy Kura catalog size");

#endif
