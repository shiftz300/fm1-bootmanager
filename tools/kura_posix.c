/* SPDX-License-Identifier: GPL-3.0-only */
#include <errno.h>
#include <stdlib.h>
#include "udp.h"

struct boot_peer {
    kura_udp udp;
    kura_resource resource;
};

/* The host supplies a connected socket and keeps it open until release. */
int fb_connect(int fd, uint32_t id, unsigned window, struct boot_peer **out, uint64_t *extent)
{
    struct boot_peer *peer = calloc(1, sizeof *peer);
    if (!peer) return ENOMEM;
    int err = kura_udp_attach(&peer->udp, fd, id, window, &peer->resource);
    if (err) {
        free(peer);
        return err;
    }
    *out = peer;
    *extent = peer->resource.extent;
    return 0;
}

int fb_read(struct boot_peer *peer, uint64_t at, void *buf, size_t size)
{
    size_t done;
    return kura_read_exact(&peer->resource, at, buf, size, &done);
}

unsigned fb_retries(const struct boot_peer *peer)
{
    return peer->udp.retries;
}

void fb_close(struct boot_peer *peer)
{
    free(peer);
}
