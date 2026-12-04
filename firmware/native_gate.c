/* SPDX-License-Identifier: GPL-3.0-only */
#include "packed/keys.h"

struct gate_info {
    uint32_t guest;
    uint32_t installer;
    uint32_t bytes;
};

extern const struct gate_info gate_info;
extern const uint8_t _start[];

uint32_t gate_target(void)
{
    if (!want_kura())
        return gate_info.guest;
    const uint8_t *source = _start + gate_info.installer;
    uint8_t *ram = (void *)0x01c30000u;
    for (unsigned i = 0; i < gate_info.bytes; ++i)
        ram[i] = source[i];
    __asm__ volatile("csync" ::: "memory");
    return (uint32_t)(uintptr_t)ram;
}
