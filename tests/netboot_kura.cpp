// SPDX-License-Identifier: GPL-3.0-only
// Host-only bridge. Replies come from the actual CYD dispatcher and object store.
#include "object_store.hpp"
#include "object_wire.hpp"
#include <SdFat.h>
#include <esp_crc.h>
#include <algorithm>
#include <arpa/inet.h>
#include <chrono>
#include <cstring>
#include <cstdio>
#include <sys/socket.h>
#include <array>
#include <fstream>
#include <iostream>
#include <iterator>
#include <vector>

uint32_t test_time;
bool fail_sync;

static int loopback(const uint8_t *secret)
{
    int fd = socket(AF_INET, SOCK_DGRAM, 0);
    if (fd < 0) {
        std::perror("Kura loopback socket");
        return 9;
    }
    sockaddr_in local{};
    local.sin_family = AF_INET;
    local.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    socklen_t size = sizeof local;
    if (bind(fd, reinterpret_cast<sockaddr *>(&local), size) ||
        getsockname(fd, reinterpret_cast<sockaddr *>(&local), &size)) {
        std::perror("Kura loopback bind");
        close(fd);
        return 10;
    }
    std::cout << ntohs(local.sin_port) << std::endl;
    std::array<uint8_t, KOW1_MAX_PACKET + 1> request{};
    std::array<uint8_t, KOW1_MAX_PACKET> reply{};
    const auto started = std::chrono::steady_clock::now();
    for (;;) {
        sockaddr_in peer{};
        size = sizeof peer;
        ssize_t n = recvfrom(fd, request.data(), request.size(), 0, reinterpret_cast<sockaddr *>(&peer), &size);
        if (n < 0) break;
        const auto elapsed = std::chrono::steady_clock::now() - started;
        test_time = std::chrono::duration_cast<std::chrono::milliseconds>(elapsed).count();
        size_t bytes = object_dispatch(secret, request.data(), n, reply.data(), reply.size());
        if (bytes) sendto(fd, reply.data(), bytes, 0, reinterpret_cast<sockaddr *>(&peer), size);
    }
    close(fd);
    return 11;
}

int main(int argc, char **argv)
{
    bool udp = argc > 1 && std::strcmp(argv[1], "--udp") == 0;
    int first = udp ? 2 : 1;
    if (argc <= first || (argc - first) % 2) return 1;
    SdFs device;
    if (object_store_open(device)) return 2;
    for (int i = first; i < argc; i += 2) {
        const char *name = argv[i];
        const uint64_t transaction = i;
        std::ifstream file(argv[i + 1], std::ios::binary);
        std::vector<uint8_t> image((std::istreambuf_iterator<char>(file)), {});
        if (image.empty() ||
            object_begin(name, transaction, 0, image.size(), esp_crc32_le(0, image.data(), image.size()))) return 3;
        for (size_t at = 0; at < image.size(); at += 1024) {
            if (object_write(name, transaction, at, image.data() + at, std::min<size_t>(1024, image.size() - at)))
                return 4;
        }
        ObjectInfo info{};
        if (object_commit(name, transaction, info)) return 5;
    }
    std::array<uint8_t, 32> secret{};
    for (size_t i = 0; i < secret.size(); ++i) secret[i] = (uint8_t)i;
    if (udp) return loopback(secret.data());
    std::array<uint8_t, KOW1_MAX_PACKET> request{}, reply{};
    uint8_t length[2];
    while (std::cin.read(reinterpret_cast<char *>(length), 2)) {
        size_t n = length[0] | (size_t)length[1] << 8;
        if (!n || n > request.size() || !std::cin.read(reinterpret_cast<char *>(request.data()), n)) return 6;
        n = object_dispatch(secret.data(), request.data(), n, reply.data(), reply.size());
        if (!n || reply[5]) return 7;
        length[0] = (uint8_t)n;
        length[1] = (uint8_t)(n >> 8);
        std::cout.write(reinterpret_cast<char *>(length), 2);
        std::cout.write(reinterpret_cast<const char *>(reply.data()), n);
    }
    return std::cout ? 0 : 8;
}
