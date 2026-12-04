/* SPDX-License-Identifier: GPL-3.0-only */
#include "keys.h"
#include "unpack.h"
#include "packed_config.h"

extern const uint8_t kura_stream[], kura_extra[], kura_first_bytes[];
#ifdef STARTUP_SIZE
extern const uint8_t startup_stream[];
#endif

uint32_t xip_target(void)
{
    if (want_kura()) {
        uint8_t *stage = (void *)0x01c20000u;
        uint8_t *stream = (void *)0x01c50000u;
        const unsigned first = (uintptr_t)kura_first_bytes;
        for (unsigned i = 0; i < KURA_PACKED; ++i)
            stream[i] = i < first ? kura_stream[i] : kura_extra[i - first];
        if (unpack_pi32(stream, KURA_PACKED, stage, KURA_SIZE, KURA_CRC)) {
            __asm__ volatile("csync" ::: "memory");
            return (uint32_t)(uintptr_t)stage;
        }
    }
#ifdef STARTUP_SIZE
    if (!unpack_pi32(startup_stream, STARTUP_PACKED, (void *)STARTUP_CACHE,
                     STARTUP_SIZE, STARTUP_CRC))
        return 0;
    __asm__ volatile("csync" ::: "memory");
#endif
    return NATIVE_ENTRY;
}
