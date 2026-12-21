/* SPDX-License-Identifier: MPL-2.0 */
/* One isolated XDJ-RX3 worker. Only the selected LOAD may supply audio.
 * See OverCue PROVIDER_PROTOCOL.md at 3bd0625, direct-source mode 3. */
#include <stdint.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <pthread.h>
#include <stdatomic.h>
#include <sys/stat.h>
#ifdef _WIN32
#include <winsock2.h>
#include <ws2tcpip.h>
#include <bcrypt.h>
#include <direct.h>
typedef SOCKET sock_t;
#define make_dir(p) _mkdir(p)
#else
#include <arpa/inet.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/statvfs.h>
#include <unistd.h>
#include <signal.h>
typedef int sock_t;
#define INVALID_SOCKET (-1)
#define closesocket close
#define make_dir(p) mkdir(p, 0700)
#endif
#include "../../mod/modules/stems/overcue/sha256.h"
#include "bank.h"

#define MAGIC "Qspt1WmJOL"
#ifdef OC_LIVE
#define MAX_SOURCE (24u * 1024u * 1024u)
#else
#define MAX_SOURCE (8u * 1024u * 1024u)
#endif
#define PAGE 131072u

/* Immutable from the moment source service starts. Never open a path from
 * a peer. Hold a snapshot to prevent the file changing under a live token. */
static struct {
    const char *local, *phone;
    struct sockaddr_in provider, broadcast;
    unsigned number, mapper, size, frames;
    uint8_t mac[6], session[8], token[32], identity[12], *audio;
    char hex[65];
    sock_t udp, tcp, discovery;
} job;
static atomic_int active, result;
static atomic_uint served;
static char discovered_ip[INET_ADDRSTRLEN];

static int link_local(uint32_t ip)
{
    return ip >= 0xa9fe0100 && ip <= 0xa9fefeff;
}

static void put32(uint8_t *p, uint32_t v)
{
    p[0] = v >> 24; p[1] = v >> 16; p[2] = v >> 8; p[3] = v;
}

static void put64(uint8_t *p, uint64_t v)
{
    put32(p, (uint32_t)(v >> 32));
    put32(p + 4, (uint32_t)v);
}

static int64_t millis(void)
{
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) exit(2);
    return (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

static int random_bytes(uint8_t *p, unsigned n)
{
#ifdef _WIN32
    return BCryptGenRandom(NULL, p, n, BCRYPT_USE_SYSTEM_PREFERRED_RNG) == 0;
#else
    FILE *f = fopen("/dev/urandom", "rb");
    if (!f) return 0;
    int ok = fread(p, 1, n, f) == n;
    fclose(f);
    return ok;
#endif
}

static int input_failure(const char *reason)
{
    fprintf(stderr, "Player %u preflight failed: %s\n", job.number, reason);
    return 0;
}

static int capacity(unsigned bytes)
{
#ifdef _WIN32
    ULARGE_INTEGER avail;
    if (!GetDiskFreeSpaceExA(".", &avail, NULL, NULL)) return input_failure("disk space unavailable");
    return avail.QuadPart >= bytes || input_failure("insufficient disk space");
#else
    struct statvfs v;
    if (statvfs(".", &v)) return input_failure("statvfs");
    unsigned long long available = (uint64_t)v.f_bavail * v.f_frsize;
    printf("USB free=%llu required=%u bytes\n", available, bytes);
    if (available < bytes) return input_failure("insufficient disk space");
    FILE *f = fopen("/proc/meminfo", "r");
    if (!f) return input_failure("cannot read meminfo");
    unsigned long free_kb = 0, cached = 0, shared = 0;
    char line[128];
    while (fgets(line, sizeof(line), f)) {
        if (sscanf(line, "MemFree: %lu", &free_kb) == 1) continue;
        if (sscanf(line, "Cached: %lu", &cached) == 1) continue;
        sscanf(line, "Shmem: %lu", &shared);
    }
    fclose(f);
    /* Leave the player's 300 MiB reserve intact during conversion. */
    unsigned long required = (300u + 24u) * 1024 + MAX_SOURCE / 1024;
    printf("RAM KiB free=%lu cached=%lu shared=%lu required=%lu\n",
           free_kb, cached, shared, required);
    return free_kb + cached >= shared + required || input_failure("insufficient RAM reserve");
#endif
}

#ifdef OC_LIVE
#include "direct.h"
#endif

static int load_source(void)
{
    uint8_t meta[36];
    FILE *f = fopen("source.info", "rb");
    if (!f) return input_failure("cannot open source.info");
    int ok = fread(meta, 1, sizeof(meta), f) == sizeof(meta) && fgetc(f) == EOF && !ferror(f);
    fclose(f);
    if (!ok) return input_failure("invalid source.info size or read error");
    unsigned packets = oc_be32(meta);
    if (!packets || packets > OC_MAX_SECONDS * 44100u / 1024u) return input_failure("AAC packet count");
    job.frames = ((packets * 1024u + 587u) / 588u) * 1280u;
    if (job.frames > 96000u * OC_MAX_SECONDS) return input_failure("track duration");
    if (!capacity(job.frames * 22u + 32u * 1024u * 1024u)) return 0;
    f = fopen("source.m4a", "rb");
    if (!f) return input_failure("cannot open source.m4a");
    long len = fseek(f, 0, SEEK_END) ? -1 : ftell(f);
    if (len > 0 && (unsigned long)len <= MAX_SOURCE) {
        rewind(f);
        job.size = (unsigned)len;
        job.audio = malloc(job.size);
    }
    ok = job.audio && fread(job.audio, 1, job.size, f) == job.size && fgetc(f) == EOF && !ferror(f);
    fclose(f);
    if (!job.size) return input_failure("AAC size or seek");
    if (!job.audio) return input_failure("AAC buffer allocation");
    if (!ok) return input_failure("AAC read");
    if (!oc_hash_equal(job.audio, job.size, meta + 4)) return input_failure("AAC digest mismatch");
    memcpy(job.identity, meta + 4, 12);
    return memcmp(job.identity, (uint8_t[12]){0}, 12) || input_failure("zero source identity");
}

static sock_t bind_socket(int type, struct in_addr ip, int port)
{
    struct sockaddr_in addr = {0};
    addr.sin_family = AF_INET;
    addr.sin_addr = ip;
    addr.sin_port = htons(port);
    sock_t s = socket(AF_INET, type, 0);
    if (s == INVALID_SOCKET) return s;
#if defined(OC_LIVE) && defined(__linux__)
    /* A previous job's accepted connection can still be in TIME_WAIT.
     * Keep UDP exclusive and never enable SO_REUSEPORT. */
    int reuse = 1;
    if (type == SOCK_STREAM && setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &reuse, sizeof(reuse))) {
        closesocket(s);
        return INVALID_SOCKET;
    }
#endif
    if (bind(s, (struct sockaddr *)&addr, sizeof(addr))) {
        closesocket(s);
        return INVALID_SOCKET;
    }
    return s;
}

static int exact(sock_t s, uint8_t *p, int n, int writing)
{
    while (n && atomic_load(&active)) {
        int got = writing ? send(s, (char *)p, n, 0) : recv(s, (char *)p, n, 0);
        if (got <= 0) return 0;
        n -= got; p += got;
    }
    return !n;
}

static void serve_file(sock_t s)
{
#ifdef _WIN32
    DWORD timeout = 4000;
#else
    struct timeval timeout = {4, 0};
#endif
    if (setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, (const char *)&timeout, sizeof(timeout)) ||
        setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, (const char *)&timeout, sizeof(timeout))) return;
    uint8_t request[56], reply[24] = "OCSR0001";
    while (exact(s, request, sizeof(request), 0)) {
        if (memcmp(request, "OCSR0001", 8)) return;
        uint64_t offset = oc_be64(request + 40);
        unsigned count = oc_be32(request + 48);
        int stale = memcmp(job.token, request + 8, 32) || !atomic_load(&active);
        int invalid = !count || count > 65536 || offset > job.size ||
                      count > job.size - offset || oc_be32(request + 52);
        unsigned status = stale ? 1 : invalid ? 2 : 0;
        put32(reply + 8, status);
        put32(reply + 12, status ? 0 : count);
        memcpy(reply + 16, request + 40, 8);
        if (!exact(s, reply, sizeof(reply), 1)) return;
        if (!status) {
            if (!exact(s, job.audio + (unsigned)offset, count, 1)) return;
            if (atomic_fetch_add(&served, count) == 0) printf("Provider reading AAC (%u bytes)\n", job.size);
        }
    }
}

static void *source_worker(void *unused)
{
    (void)unused;
    while (atomic_load(&active)) {
        struct sockaddr_in addr;
        socklen_t len = sizeof(addr);
        sock_t peer = accept(job.tcp, (struct sockaddr *)&addr, &len);
        if (peer == INVALID_SOCKET) break;
        if (addr.sin_addr.s_addr == job.provider.sin_addr.s_addr) {
            puts("Provider connected to TCP 50003");
            serve_file(peer);
        }
        closesocket(peer);
    }
    return NULL;
}

static void *bank_worker(void *unused)
{
    (void)unused;
    int rc = oc_fetch_bank(job.local, job.phone, job.mapper, job.hex, job.frames);
    atomic_store(&result, rc ? rc : 1);
    return NULL;
}

static int transmit(const uint8_t *p, int n, struct sockaddr_in *dest)
{
    sock_t fd = dest->sin_port == htons(50000) ? job.discovery : job.udp;
    return sendto(fd, (const char *)p, n, 0, (struct sockaddr *)dest, sizeof(*dest)) == n;
}

static int announce(struct in_addr ip)
{
    uint8_t hello[54] = MAGIC "\x06\x00" "XDJ-RX3";
#ifdef _WIN32
    memcpy(hello + 12, "XDJ-RX3 PC test", 15);
#endif
    memcpy(hello + 32, "\x01\x02\x00\x36", 4);
    hello[36] = job.number; hello[37] = 1;
    memcpy(hello + 38, job.mac, 6);
    memcpy(hello + 44, &ip, 4);
    hello[48] = hello[52] = 1;
    uint8_t profile[48] = MAGIC "\xf1\x01";
    profile[12] = job.number;
    profile[15] = 1;
    memcpy(profile + 16, &ip, 4);
    memcpy(profile + 20, "OVPC", 4);
    memcpy(profile + 24, job.session, 8);
    put32(profile + 32, 1);
    if (!transmit(hello, 54, &job.broadcast)) return 0;
    /* USB discovery starts with a keepalive only. OVPC always goes to one peer. */
    if (!job.provider.sin_addr.s_addr) return 1;
    /* A Wi-Fi AP may hold broadcasts until the next DTIM. Give the
     * explicitly selected phone the keepalive on its unicast route too. */
    if (job.mapper == 111) {
        struct sockaddr_in direct = job.provider;
        direct.sin_port = htons(50000);
        if (!transmit(hello, 54, &direct)) return 0;
    }
    return transmit(profile, 48, &job.provider);
}

static int command(unsigned action)
{
    static unsigned seq;
    uint8_t p[112] = MAGIC "\xf1\x07";
    p[12] = action; p[13] = job.number;
    memcpy(p + 14, "SW", 2);
    put32(p + 16, ++seq);
    memcpy(p + 20, "OVRC", 4);
    memcpy(p + 24, job.token, 32);
    memcpy(p + 56, job.identity, 12);
    put32(p + 68, (50003u << 16) | 3);
    put32(p + 76, job.size);
    put32(p + 84, job.frames);
    /* Bench playhead remains at the first coded AAC frame. */
    put32(p + 100, 3);
    if (!transmit(p, sizeof(p), &job.provider)) return 0;
    if (action == 1) {
        /* Optional title never includes the user's local filename. */
#ifdef OC_LIVE
        static const char title[] = "RX3 Live";
#else
        static const char title[] = "RX3 Toolkit test";
#endif
        uint8_t label[72 + sizeof(title) - 1] = {0};
        memcpy(label, p, 68);
        label[11] = 10;
        label[69] = sizeof(title) - 1;
        memcpy(label + 72, title, sizeof(title) - 1);
        transmit(label, sizeof(label), &job.provider);
    }
    return 1;
}

/* PLAYER_ACK v9: this bench has no native library track. A direct AAC
 * generation must never be reported as a library bundle or a ready deck. */
static void answer_poll(const uint8_t *p, struct sockaddr_in *sender)
{
    static int64_t last;
    static uint64_t seq;
    int64_t now = millis();
    if ((last && now - last < 400) || (p[12] && p[12] != job.number) ||
        memcmp(p + 13, (uint8_t[7]){0}, 7) || memcmp(p + 24, &sender->sin_addr, 4) ||
        oc_be32(p + 28) || !oc_be64(p + 32)) return;
    last = now;
    if (!seq) puts("Received OVRD player poll");
    uint8_t reply[128] = MAGIC "\xf1\x09";
    reply[12] = job.number;
    memcpy(reply + 20, "OVRD", 4);
    memcpy(reply + 32, p + 32, 8);
    memcpy(reply + 40, job.session, 8);
    put64(reply + 64, ++seq);
    put64(reply + 72, (uint64_t)now);
    reply[80] = 3; reply[81] = 232; /* valid 1000 ms */
    put32(reply + 96, UINT32_MAX);
    transmit(reply, sizeof(reply), sender);
}

/* Never accept another provider's advertised IP or another load generation. */
static int receive_status(unsigned *sequence, int seen, struct in_addr local)
{
    uint8_t p[512];
    struct sockaddr_in addr;
    socklen_t len = sizeof(addr);
    int n = recvfrom(job.udp, (char *)p, sizeof(p), 0, (struct sockaddr *)&addr, &len);
    if (n < 28 || memcmp(p, MAGIC "\xf1", 11)) return 0;
    int queue = p[11] == 5 && p[12] <= 8 && n == 28 + 12 * p[12] &&
                !memcmp(p + 14, "SW", 2) && !memcmp(p + 20, "OVRC", 4) &&
                !memcmp(p + 24, &addr.sin_addr, 4);
    if (!job.provider.sin_addr.s_addr) {
        /* Pin the first validated provider for the whole tone session. The
         * loopback simulator is the only case where both addresses coincide. */
        uint32_t peer = ntohl(addr.sin_addr.s_addr);
        if (!queue || !(p[13] & 4)) return 0;
        if (job.mapper == 111 ? !link_local(peer) || addr.sin_addr.s_addr == local.s_addr
                              : peer != 0x7f000001) return 0;
        if (!inet_ntop(AF_INET, &addr.sin_addr, discovered_ip, sizeof(discovered_ip))) return -1;
        job.provider.sin_addr = addr.sin_addr;
        job.phone = discovered_ip;
        printf("Discovered OverCue provider %s from queue v5\n", job.phone);
        /* Wait for another queue after the first compatibility announcement. */
        return announce(local) ? 0 : -1;
    }
    if (addr.sin_addr.s_addr != job.provider.sin_addr.s_addr) return 0;
    if (n == 40 && p[11] == 8 && !memcmp(p + 20, "OVRD", 4)) {
        answer_poll(p, &addr);
        return 0;
    }
    if (memcmp(p + 14, "SW", 2) || memcmp(p + 20, "OVRC", 4)) return 0;
    if (queue) {
        static int logged;
        if (!logged) printf("Queue v5 flags=%u (direct AAC requires bit 2)\n", p[13]);
        logged = 1;
        return (p[13] & 4) ? 6 : 0;
    }
    if (p[11] != 8 || n != 96 || p[13] != job.number || !atomic_load(&active) ||
        memcmp(p + 24, job.token, 32) || memcmp(p + 76, &addr.sin_addr, 4) ||
        memcmp(p + 80, (uint8_t[16]){0}, 16)) return 0;
    unsigned seq = oc_be32(p + 16);
    if (seen && (int32_t)(seq - *sequence) <= 0) return 0;
    if (p[12] == 5) {
        fprintf(stderr, "Provider error %u, pages %u/%u\n", p[62],
                (p[56] << 8) | p[57], (p[58] << 8) | p[59]);
        return -1;
    }
    unsigned published = (p[56] << 8) | p[57], total = (p[58] << 8) | p[59];
    if (p[12] < 1 || p[12] > 4 || p[62] || p[63] > 2 || published > total ||
        total != (job.frames * 4 + PAGE - 1) / PAGE ||
        oc_be64(p + 64) != job.frames || oc_be32(p + 72) != PAGE) return 0;
    *sequence = seq;
    static unsigned last, state;
    if (!seen || last != published || state != p[12]) {
        printf("STATUS state=%u pages=%u/%u\n", p[12], published, total);
        last = published; state = p[12];
    }
    return p[12];
}

static int transfer(struct in_addr ip)
{
    int64_t start = millis(), next_hello = 0, next_request = 0, next_demand = 0, last = 0;
    int fetching = 0, seen = 0;
    unsigned seq = 0;
    pthread_t thread;
#ifdef OC_LIVE
    int64_t next_check = 0;
#endif
    while (millis() - start < OC_TRANSFER_MS) {
        int64_t now = millis();
#ifdef OC_LIVE
        if (now >= next_check) {
            if (!oc_live_current()) return 0;
            next_check = now + 200;
        }
#endif
        if (now >= next_hello) {
            if (!announce(ip)) return 0;
            next_hello = now + 900;
        }
        if (!atomic_load(&active)) {
            if (now - start > 90000) { fputs("No compatible direct AAC queue\n", stderr); return 0; }
        } else {
            if (now - last > 10000) { fputs("Provider timed out\n", stderr); return 0; }
            if (!seen && now >= next_request) {
                if (!command(1)) return 0;
                next_request = now + 2000;
                next_demand = now + 600;
            } else if (now >= next_demand) {
                if (!command(4)) return 0;
                next_demand = now + 600;
            }
        }
        int rc = atomic_load(&result);
        if (rc) {
            if (rc != 1) fprintf(stderr, "Bank validation or read failed (%d)\n", rc);
            return rc == 1;
        }
        fd_set readfds;
        FD_ZERO(&readfds);
        FD_SET(job.udp, &readfds);
        struct timeval timeout = {0, 50000};
        int ready = select((int)job.udp + 1, &readfds, NULL, NULL, &timeout);
        if (ready < 0) return 0;
        if (!ready) continue;
        int state = receive_status(&seq, seen, ip);
        if (state < 0) return 0;
        if (state == 6 && !atomic_load(&active) && (job.mapper != 111 || now - start >= 4000)) {
            puts("Direct AAC queue confirmed; requesting separation");
            atomic_store(&active, 1);
            if (pthread_create(&thread, NULL, source_worker, NULL)) return 0;
            last = now;
        } else if (state >= 1 && state <= 4) {
            last = now;
            seen = 1;
            /* First qualification gate: fetch every role only after READY.
             * Even then an individual table entry may still be missing. */
            if (state == 4 && !fetching) {
                if (pthread_create(&thread, NULL, bank_worker, NULL)) return 0;
                fetching = 1;
            }
        }
    }
    fputs("Bench deadline exceeded\n", stderr);
    return 0;
}

int main(int argc, char **argv)
{
#ifdef _WIN32
    WSADATA wsa;
    if (WSAStartup(MAKEWORD(2, 2), &wsa)) return 1;
#else
    signal(SIGPIPE, SIG_IGN);
    umask(0077);
#endif
    setvbuf(stdout, NULL, _IONBF, 0);
    int lan = 0;
#ifdef _WIN32
    lan = argc == 6;
#endif
    if ((!lan && argc != 5) || strlen(argv[4]) != 1 || argv[4][0] < '1' || argv[4][0] > '6') {
        fputs("usage: oc-player LOCAL_IP PHONE_IP_OR_AUTO LOCAL_MAC PLAYER_NUMBER\n", stderr);
        return 2;
    }
    job.local = argv[1]; job.phone = argv[2]; job.number = argv[4][0] - '0';
    struct in_addr ip;
    job.provider.sin_family = job.broadcast.sin_family = AF_INET;
    job.provider.sin_port = htons(50002);
    job.broadcast.sin_port = htons(50000);
    int discover = !strcmp(job.phone, "auto");
    if (inet_pton(AF_INET, job.local, &ip) != 1 ||
        (!discover && inet_pton(AF_INET, job.phone, &job.provider.sin_addr) != 1)) return 2;
    uint32_t a = ntohl(ip.s_addr), b = ntohl(job.provider.sin_addr.s_addr);
    int sim = a == 0x7f000001 && (discover || b == 0x7f000001);
    if (discover && lan) return 2;
    if (!lan && !sim && (!link_local(a) || (!discover && (a == b || !link_local(b))))) {
        fputs("Only isolated IPv4 link-local /16 supported\n", stderr);
        return 2;
    }
    job.mapper = sim ? 50111 : 111;
    job.broadcast.sin_addr.s_addr = htonl(sim ? a : 0xa9feffffu);
#ifdef _WIN32
    /* Explicit PC qualification on one private subnet, no routed peers. */
    if (lan) {
        char *end;
        long prefix = strtol(argv[5], &end, 10);
        if (*end || prefix < 16 || prefix > 30 || a == b ||
            !(a >> 24 == 10 || a >> 20 == 0xac1 || a >> 16 == 0xc0a8)) return 2;
        uint32_t mask = UINT32_MAX << (32 - prefix);
        if ((a & mask) != (b & mask) || !(b & ~mask) || (b | mask) == UINT32_MAX) return 2;
        job.broadcast.sin_addr.s_addr = htonl(a | ~mask);
    }
#endif
    unsigned octets[6];
    char extra;
    if (sscanf(argv[3], "%2x:%2x:%2x:%2x:%2x:%2x%c", &octets[0], &octets[1],
        &octets[2], &octets[3], &octets[4], &octets[5], &extra) != 6) return 2;
    for (unsigned i = 0; i < 6; i++) job.mac[i] = octets[i];
    if ((job.mac[0] & 1) || !memcmp(job.mac, (uint8_t[6]){0}, 6)) return 2;
    if (!random_bytes(job.session, 8) || !random_bytes(job.token, 32) ||
        !memcmp(job.session, (uint8_t[8]){0}, 8) || !memcmp(job.token, (uint8_t[32]){0}, 32)) return 2;
    for (unsigned i = 0; i < 32; i++) sprintf(job.hex + 2*i, "%02x", job.token[i]);

    struct stat st;
#ifdef OC_LIVE
    const char *direct = getenv("OC_DIRECT");
    if (direct && !strcmp(direct, "1") && !oc_prepare_direct()) return 2;
#endif
    if (!load_source()) return 2;
    if (!stat("capture", &st)) { input_failure("capture already exists"); return 2; }
    if (errno != ENOENT) { input_failure("cannot check capture directory"); return 2; }
    printf("Player %u preflight OK: %u AAC bytes, %u frames\n", job.number, job.size, job.frames);
    struct in_addr any = {0};
    job.udp = bind_socket(SOCK_DGRAM, sim ? ip : any, sim ? 50102 : 50002);
    /* The RX3 already owns UDP 50000. Only the destination must use that
     * port. A separate send-only socket leaves the deck's listener alone. */
    job.discovery = bind_socket(SOCK_DGRAM, ip, sim || !lan ? 0 : 50000);
    job.tcp = bind_socket(SOCK_STREAM, ip, 50003);
    int yes = 1;
    if (job.udp == INVALID_SOCKET || job.tcp == INVALID_SOCKET || job.discovery == INVALID_SOCKET ||
        listen(job.tcp, 2) ||
        setsockopt(job.discovery, SOL_SOCKET, SO_BROADCAST, (const char *)&yes, sizeof(yes))) {
        if (job.udp == INVALID_SOCKET) fputs("Cannot bind control UDP 50002\n", stderr);
        if (job.discovery == INVALID_SOCKET) fputs("Cannot bind discovery sender\n", stderr);
        if (job.tcp == INVALID_SOCKET) fputs("Cannot bind source TCP 50003\n", stderr);
        fputs("Network setup failed. Leave existing services alone.\n", stderr);
        return 2;
    }
    if (make_dir("capture.part") || chdir("capture.part")) {
        fputs("Need a fresh test directory without capture.part\n", stderr);
        return 2;
    }
    puts("XDJ-RX3 waiting for OverCue Stems");
    int ok = transfer(ip);
    if (atomic_exchange(&active, 0)) {
        command(3);
        printf("Source bytes sent including repeat reads: %u\n", atomic_load(&served));
    }
    if (!ok) return 1;
    uint8_t frames[4];
    put32(frames, job.frames);
    FILE *meta = fopen("frames.be", "wb");
    if (!meta) return 1;
    int saved = fwrite(frames, 1, 4, meta) == 4;
    if (fclose(meta) || !saved || chdir("..") || rename("capture.part", "capture")) return 1;
    printf("Verified complete capture: %u frames per role at 96 kHz\n", job.frames);
#ifdef OC_TWO_TRACK
    if (oc_render_pair(job.frames)) {
        fputs("Could not render a complete aligned pair\n", stderr);
        return 1;
    }
#endif
    return 0;
}
