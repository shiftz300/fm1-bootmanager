/* SPDX-License-Identifier: GPL-3.0-only
 * Bounded Upkr byte-stream decoder with two parity contexts. The flash input
 * and the SRAM destination are disjoint. The caller supplies both lengths. */
#include <stdint.h>

struct upkr_reader {
    const uint8_t *next, *end;
    uint32_t state;
    uint8_t probabilities[641];
    int exhausted;
};

static unsigned upkr_bit(struct upkr_reader *r, unsigned context) {
    while (r->state < 4096) {
        if (r->next == r->end) {
            r->exhausted = 1;
            return 0;
        }
        r->state = (r->state << 8) | *r->next++;
    }
    unsigned p = r->probabilities[context], low = r->state & 255, high = r->state >> 8;
    if (low < p) {
        r->state = p * high + low;
        r->probabilities[context] = p + ((256 - p + 8) >> 4);
        return 1;
    }
    r->state = (256 - p) * high + low - p;
    r->probabilities[context] = p - ((p + 8) >> 4);
    return 0;
}

static uint32_t upkr_integer(struct upkr_reader *r, unsigned context) {
    uint32_t v = 0;
    for (unsigned bit = 0; bit < 31; ++bit, context += 2) {
        if (!upkr_bit(r, context))
            return v | (1u << bit);
        v |= upkr_bit(r, context + 1) << bit;
    }
    return 0;
}

static int unpack_pi32(const uint8_t *input, unsigned packed, uint8_t *out, unsigned size,
                       uint32_t expected_crc) {
    struct upkr_reader r;
    r.next = input;
    r.end = input + packed;
    r.state = 0;
    r.exhausted = 0;
    for (unsigned i = 0; i < sizeof r.probabilities; ++i)
        r.probabilities[i] = 128;
    unsigned pos = 0, offset = 0, last_match = 0;
    while (!r.exhausted) {
        unsigned base = (pos & 1u) * 256;
        if (!upkr_bit(&r, base)) {
            if (pos == size)
                return 0;
            unsigned byte = 1;
            while (byte < 256)
                byte = byte * 2 + upkr_bit(&r, base + byte);
            out[pos++] = (uint8_t)byte;
            last_match = 0;
            continue;
        }
        if (last_match || upkr_bit(&r, 512)) {
            unsigned n = upkr_integer(&r, 513);
            if (n == 1)
                break;
            offset = n - 1u;
        }
        unsigned length = upkr_integer(&r, 577);
        if (!offset || offset > pos || !length || length > size - pos)
            return 0;
        for (unsigned i = 0; i < length; ++i, ++pos)
            out[pos] = out[pos - offset];
        last_match = 1;
    }
    if (r.exhausted || pos != size || r.next != r.end)
        return 0;
    /* Restore pi32v2 CALL's 22-bit halfword displacement. The encoder uses
     * the same scan over data as well as code, so it is exactly reversible. */
    for (unsigned i = 0; i + 4 <= size; i += 2) {
        if (out[i + 1] != 0xea || (out[i] & 0xc0) != 0x80)
            continue;
        uint32_t v = ((out[i] & 63u) << 16) | out[i + 2] | ((uint32_t)out[i + 3] << 8);
        v -= i / 2;
        out[i] = (uint8_t)(0x80 | ((v >> 16) & 63));
        out[i + 2] = (uint8_t)v;
        out[i + 3] = (uint8_t)(v >> 8);
        i += 2;
    }
    uint32_t crc = ~0u;
    for (unsigned i = 0; i < size; ++i) {
        crc ^= out[i];
        for (unsigned j = 0; j < 8; ++j)
            crc = (crc >> 1) ^ ((0u - (crc & 1u)) & 0xedb88320u);
    }
    return ~crc == expected_crc;
}
