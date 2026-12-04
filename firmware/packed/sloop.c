/* SPDX-License-Identifier: GPL-3.0-only */
#include "unpack.h"
#include "packed_config.h"
extern const uint8_t packed_data[];
#ifdef KURA_SIZE
#include "keys.h"
extern const uint8_t kura_stream[], pairing_record[];
#endif

void boot_sloop(void) {
#ifdef KURA_SIZE
    if (want_kura()) {
        uint8_t *stage = (void *)0x01c20000u;
        if (!unpack_pi32(kura_stream, KURA_PACKED, stage, KURA_SIZE, KURA_CRC))
            return;
        __asm__ volatile("csync" ::: "memory");
        ((void (*)(const uint8_t *))(uintptr_t)stage)(pairing_record);
        return;
    }
#endif
    uint8_t *ram = (uint8_t *)0x01c30000;
    if (!unpack_pi32(packed_data, PACKED_SIZE, ram, GUEST_SIZE, GUEST_CRC))
        return;
    __asm__ volatile("csync" ::: "memory");
    ((void (*)(unsigned))(uintptr_t)ram)(60);
}
