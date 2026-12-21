/* SPDX-License-Identifier: MPL-2.0 */
/* Read-only subset of ONC RPC v2 and NFSv2 (RFC 1057, RFC 1094). OverCue
 * uses UTF-16LE names inside otherwise big-endian XDR messages. */
#if !defined(_WIN32) && !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif
#include "nfs.h"
#include <stdlib.h>
#include <string.h>
#include <time.h>

#ifdef _WIN32
#include <winsock2.h>
#include <ws2tcpip.h>
#else
#include <arpa/inet.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>
typedef int SOCKET;
#define INVALID_SOCKET (-1)
#define closesocket close
#endif

enum {
    PORTMAP = 100000, MOUNT_PROGRAM = 100005, NFS_PROGRAM = 100003,
    RPC_HEADER = 40, ATTR_SIZE = 68, CHUNK = 8192, WAIT_MS = 120
};

struct oc_nfs {
    SOCKET fd;
    struct sockaddr_in peer;
    uint32_t xid;
    oc_handle root;
    uint8_t call[RPC_HEADER + 32 + 4 + 256];
    uint8_t response[CHUNK + 512];
};

static void put32(uint8_t *p, uint32_t value)
{
    value = htonl(value);
    memcpy(p, &value, 4);
}

static uint32_t get32(const uint8_t *p)
{
    uint32_t value;
    memcpy(&value, p, 4);
    return ntohl(value);
}

static uint64_t now_ms(void)
{
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) return UINT64_MAX;
    return (uint64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

/* Use a connected datagram socket to reject replies from other IPs or ports.
 * The portmapper may select ports, never another host. */
static int use_port(oc_nfs *n, unsigned port)
{
    if (!port || port > 65535) return -1;
    n->peer.sin_port = htons((uint16_t)port);
    return connect(n->fd, (struct sockaddr *)&n->peer, sizeof(n->peer));
}

/* Arguments are staged directly after the fixed AUTH_NULL call header.
 * On success return the result length, excluding RPC envelope and verifier. */
static int rpc(oc_nfs *n, unsigned program, unsigned version, unsigned proc,
               unsigned args, const uint8_t **result)
{
    uint8_t *q = n->call, *r = n->response;
    if (args > sizeof(n->call) - RPC_HEADER) return -1;
    memset(q, 0, RPC_HEADER);
    put32(q, ++n->xid);
    put32(q + 8, 2);
    put32(q + 12, program);
    put32(q + 16, version);
    put32(q + 20, proc);
    int size = RPC_HEADER + (int)args;
    for (unsigned attempt = 0; attempt < 3; ++attempt) {
        if (send(n->fd, (const char *)q, size, 0) != size) return -1;
        /* Bound delayed duplicate replies as well as timeouts. */
        for (unsigned i = 0; i < 4; ++i) {
            int got = recv(n->fd, (char *)r, sizeof(n->response), 0);
            if (got < 0) break;
            if (got < 4 || get32(r) != n->xid) continue;
            if (got < 24 || get32(r + 4) != 1 || get32(r + 8) != 0) return -1;
            uint32_t verifier = get32(r + 16);
            if (verifier > 400) return -1;
            int header = 24 + (int)((verifier + 3) & ~3u);
            if (got < header || get32(r + header - 4) != 0) return -1;
            *result = r + header;
            return got - header;
        }
    }
    return -1;
}

static unsigned get_port(oc_nfs *n, unsigned program, unsigned version)
{
    const uint8_t *r;
    uint8_t *a = n->call + RPC_HEADER;
    put32(a, program);
    put32(a + 4, version);
    put32(a + 8, IPPROTO_UDP);
    put32(a + 12, 0);
    return rpc(n, PORTMAP, 2, 3, 16, &r) == 4 ? get32(r) : 0;
}

/* The only paths this receiver needs are ASCII literals and hex digests. */
static unsigned name_xdr(uint8_t *dst, const char *s, unsigned length)
{
    unsigned padded = (length * 2 + 3) & ~3u;
    put32(dst, length * 2);
    memset(dst + 4, 0, padded);
    for (unsigned i = 0; i < length; ++i) dst[4 + i * 2] = (uint8_t)s[i];
    return 4 + padded;
}

void oc_unmount(oc_nfs *n)
{
    if (!n) return;
    if (n->fd != INVALID_SOCKET) closesocket(n->fd);
    free(n);
}

static int address(struct sockaddr_in *addr, const char *ip)
{
    addr->sin_family = AF_INET;
    if (!ip || inet_pton(AF_INET, ip, &addr->sin_addr) != 1) return -1;
    unsigned first = ntohl(addr->sin_addr.s_addr) >> 24;
    return first && first < 224 ? 0 : -1;
}

oc_nfs *oc_mount(const char *local_ip, const char *provider_ip, unsigned mapper_port)
{
    struct sockaddr_in local = {0};
    oc_nfs *n = calloc(1, sizeof(*n));
    if (!n) return NULL;
    n->fd = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
#ifdef _WIN32
    DWORD timeout = WAIT_MS;
#else
    struct timeval timeout = {0, WAIT_MS * 1000};
#endif
    if (n->fd == INVALID_SOCKET || address(&local, local_ip) ||
        address(&n->peer, provider_ip) ||
        setsockopt(n->fd, SOL_SOCKET, SO_RCVTIMEO, (const char *)&timeout, sizeof(timeout)) ||
        setsockopt(n->fd, SOL_SOCKET, SO_SNDTIMEO, (const char *)&timeout, sizeof(timeout)) ||
        bind(n->fd, (struct sockaddr *)&local, sizeof(local)) || use_port(n, mapper_port))
        goto failed;
    n->xid = (uint32_t)now_ms();
    unsigned mount_port = get_port(n, MOUNT_PROGRAM, 1);
    unsigned nfs_port = get_port(n, NFS_PROGRAM, 2);
    if (!nfs_port || use_port(n, mount_port)) goto failed;
    unsigned args = name_xdr(n->call + RPC_HEADER, "/C/", 3);
    const uint8_t *r;
    if (rpc(n, MOUNT_PROGRAM, 1, 1, args, &r) != 36 || get32(r)) goto failed;
    memcpy(n->root.data, r + 4, 32);
    if (!use_port(n, nfs_port)) return n;
failed:
    oc_unmount(n);
    return NULL;
}

int oc_lookup(oc_nfs *n, const char *path, oc_handle *out)
{
    if (!n || !path || !out) return -1;
    oc_handle dir = n->root;
    uint8_t *a = n->call + RPC_HEADER;
    for (unsigned depth = 0; depth < 8; ++depth) {
        unsigned len = 0;
        while (path[len] && path[len] != '/') {
            if (len >= 127 || path[len] < ' ' || path[len] > '~' || path[len] == '\\') return -1;
            ++len;
        }
        if (!len || (len == 1 && path[0] == '.') || (len == 2 && !memcmp(path, "..", 2))) return -1;
        memcpy(a, dir.data, 32);
        unsigned args = 32 + name_xdr(a + 32, path, len);
        const uint8_t *r;
        if (rpc(n, NFS_PROGRAM, 2, 4, args, &r) != 36 + ATTR_SIZE || get32(r)) return -1;
        memcpy(dir.data, r + 4, 32);
        if (!path[len]) {
            *out = dir;
            return 0;
        }
        path += len + 1;
    }
    return -1;
}

int oc_size(oc_nfs *n, const oc_handle *handle, uint32_t *out)
{
    if (!n || !handle || !out) return -1;
    memcpy(n->call + RPC_HEADER, handle->data, 32);
    const uint8_t *r;
    if (rpc(n, NFS_PROGRAM, 2, 1, 32, &r) != 4 + ATTR_SIZE || get32(r)) return -1;
    *out = get32(r + 4 + 20);
    return 0;
}

int oc_read_at(oc_nfs *n, const oc_handle *handle, uint32_t offset,
               void *buf, unsigned length)
{
    if (!n || !handle || !buf || !length || length > 256u * 1024u ||
        length > UINT32_MAX - offset) return -1;
    uint8_t *dst = buf, *a = n->call + RPC_HEADER;
    memcpy(a, handle->data, 32);
    uint64_t deadline = now_ms() + 3000;
    for (unsigned i = 0; length; ++i) {
        if (i >= 256 || now_ms() >= deadline) return -1;
        unsigned count = length < CHUNK ? length : CHUNK;
        put32(a + 32, offset);
        put32(a + 36, count);
        put32(a + 40, count);
        const uint8_t *r;
        int size = rpc(n, NFS_PROGRAM, 2, 6, 44, &r);
        if (size < ATTR_SIZE + 8 || get32(r)) return -1;
        uint32_t got = get32(r + 4 + ATTR_SIZE);
        if (!got || got > count || size != ATTR_SIZE + 8 + (int)((got + 3) & ~3u)) return -1;
        memcpy(dst, r + 8 + ATTR_SIZE, got);
        dst += got;
        offset += got;
        length -= got;
    }
    return 0;
}
