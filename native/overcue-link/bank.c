/* SPDX-License-Identifier: MPL-2.0 */
/* Detached bench worker. No player callbacks, playback or USB index writes. */
#if !defined(_WIN32) && !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif
#include "bank.h"
#include "nfs.h"
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include <zlib.h>
#ifdef _WIN32
#include <io.h>
#define sync_file _commit
#else
#define sync_file fsync
#endif
#include "../../mod/modules/stems/overcue/json.h"
#include "../../mod/modules/stems/overcue/sha256.h"

#define PAGE_BYTES 131072u
#define MAX_FRAMES (OC_MAX_SECONDS * 96000u)
#define MAX_PAGES ((MAX_FRAMES * 4u + PAGE_BYTES - 1u) / PAGE_BYTES)
#define MAX_TABLE (24u + 48u * MAX_PAGES)
#define MAX_INDEX 16384u

static const char *const roles[] = {"vocal", "drums",
#ifndef OC_LIVE
                                    "harmonics",
#endif
                                    "full-mix"};
static const struct timespec retry_pause = {0, 150000000};
#define ROLE_COUNT (sizeof(roles) / sizeof(roles[0]))

struct role {
    char name[32];
    FILE *file;
    unsigned saved, retries, next;
    uint8_t entries[MAX_PAGES][48];
    uint8_t written[MAX_PAGES];
};

struct bank {
    struct role role[ROLE_COUNT];
    uint8_t table[MAX_TABLE], compressed[PAGE_BYTES + 65536], pcm[PAGE_BYTES];
    unsigned pages, bytes, remaining;
    time_t start, idle, stop;
};

static time_t seconds(void)
{
    struct timespec t;
    return clock_gettime(CLOCK_MONOTONIC, &t) ? (time_t)-1 : t.tv_sec;
}

static int expired(const struct bank *b)
{
    time_t now = seconds();
    return now < 0 || now >= b->idle || now >= b->stop;
}

/* The USB hook redirects stdout to session.log. Preserve milestones even
 * when the player exits before the shell's final sync. Never sync a pipe. */
static void sync_log(void)
{
    fflush(stdout);
#ifndef _WIN32
    struct stat s;
    if (!fstat(STDOUT_FILENO, &s) && S_ISREG(s.st_mode) && fsync(STDOUT_FILENO))
        fprintf(stderr, "Session log sync error errno=%d\n", errno);
#endif
}

static int retry_read(struct role *r, const char *stage, unsigned page)
{
    if (++r->retries == 1 || r->retries % 32 == 0) {
        printf("Bank retry %s stage=%s page=%u attempts=%u\n", r->name, stage, page, r->retries);
        sync_log();
    }
    return 1;
}

static int storage_error(const struct role *r, const char *stage)
{
    fprintf(stderr, "Bank storage error %s stage=%s saved=%u errno=%d\n",
            r->name, stage, r->saved, errno);
    sync_log();
    return -1;
}

static int number(struct oc_json *j, const char *key, unsigned expected)
{
    unsigned n;
    return oc_number(j, oc_key(j, 0, key), &n) && n == expected;
}

static int check_index(oc_nfs *nfs, const char *token, unsigned frames)
{
    char path[128], value[65];
    oc_handle file;
    uint32_t size;
    snprintf(path, sizeof(path), "CDJMODS/ephemeral/%s/index.json", token);
    if (oc_lookup(nfs, path, &file) || oc_size(nfs, &file, &size)) return -1;
    if (!size || size > MAX_INDEX) return -2;
    /* Each token consumes at least one input byte in the shared parser. */
    char *data = malloc(size);
    struct oc_token *tokens = calloc(size, sizeof(*tokens));
    int result = -1;
    if (data && tokens && !oc_read_at(nfs, &file, 0, data, size)) {
        struct oc_json j = {data, size, 0, 0, tokens};
        int root = oc_value(&j, 0);
        oc_space(&j);
        result = root == 0 && j.pos == size &&
            oc_string(&j, oc_key(&j, 0, "schema"), value, sizeof(value)) &&
            !strcmp(value, "overcue-ephemeral/1") &&
            oc_string(&j, oc_key(&j, 0, "bundle"), value, sizeof(value)) &&
            !strcmp(value, token) && number(&j, "frames", frames) &&
            number(&j, "three_part", 2) && number(&j, "progressive", 1) &&
            number(&j, "page_bytes", PAGE_BYTES) ? 0 : -2;
    }
    free(tokens);
    free(data);
    return result;
}

/* A published entry cannot change or disappear. The provider may leave gaps
 * or publish the last page first. Never assume a contiguous ready prefix. */
static int refresh(struct bank *b, struct role *r)
{
    static const uint8_t empty[48] = {0};
    const uint8_t *h = b->table;
    if (memcmp(h, "OVPGZ001", 8) || oc_be32(h + 8) != PAGE_BYTES ||
        oc_be32(h + 12) != b->pages || oc_be64(h + 16) != b->bytes) return -2;
    for (unsigned i = 0; i < b->pages; ++i) {
        const uint8_t *p = h + 24 + i * 48;
        if (memcmp(r->entries[i], empty, 48) && memcmp(r->entries[i], p, 48)) return -2;
        /* Never trust offsets or hashes until publication is complete. */
        if (!oc_be32(p + 8)) continue;
        uint64_t offset = oc_be64(p);
        unsigned length = oc_be32(p + 8);
        unsigned expected = i + 1 == b->pages ? b->bytes - i * PAGE_BYTES : PAGE_BYTES;
        if (oc_be32(p + 12) != expected || length > expected + 65536u ||
            offset < 24u + b->pages * 48u || offset > UINT32_MAX - length) return -2;
        memcpy(r->entries[i], p, 48);
    }
    return 0;
}

static int unpack(struct bank *b, const uint8_t *entry)
{
    z_stream z = {0};
    z.next_in = b->compressed;
    z.avail_in = oc_be32(entry + 8);
    z.next_out = b->pcm;
    z.avail_out = oc_be32(entry + 12);
    if (inflateInit(&z) != Z_OK) return -1;
    int rc = inflate(&z, Z_FINISH);
    int exact = rc == Z_STREAM_END && !z.avail_in && !z.avail_out;
    inflateEnd(&z);
    return exact && oc_hash_equal(b->pcm, oc_be32(entry + 12), entry + 16) ? 0 : -2;
}

/* A temporarily absent file or an expired NFS handle requires a new lookup.
 * Only verified bytes are written, at their logical PCM position. */
static int sweep(struct bank *b, oc_nfs *nfs, const char *token, unsigned index)
{
    struct role *r = &b->role[index];
    char path[160];
    oc_handle file;
    snprintf(path, sizeof(path), "CDJMODS/stems/%s/stems-sidecar-%s.s16le.pgz",
             token, roles[index]);
    if (oc_lookup(nfs, path, &file)) return retry_read(r, "lookup", 0);
    if (oc_read_at(nfs, &file, 0, b->table, 24 + b->pages * 48))
        return retry_read(r, "table", 0);
    if (refresh(b, r)) {
        fprintf(stderr, "Bank invalid table %s\n", r->name);
        return -2;
    }
    for (unsigned i = 0; i < b->pages; ++i) {
        const uint8_t *p = r->entries[i];
        unsigned length = oc_be32(p + 8), bytes = oc_be32(p + 12);
        if (r->written[i] || !length) continue;
        if (expired(b)) return -1;
        if (oc_read_at(nfs, &file, (uint32_t)oc_be64(p), b->compressed, length))
            return retry_read(r, "audio", i + 1);
        int rc = unpack(b, p);
        if (rc) {
            fprintf(stderr, "Bank decode or integrity error %s page=%u\n", r->name, i + 1);
            return rc;
        }
        if ((i != r->next && fseek(r->file, (long)(i * PAGE_BYTES), SEEK_SET)) ||
            fwrite(b->pcm, 1, bytes, r->file) != bytes) return storage_error(r, "write");
        r->next = i + 1;
        r->written[i] = 1;
        ++r->saved;
        --b->remaining;
        /* Bound the uncommitted window to 16 MiB per role. This is the
         * detached transfer worker, never the audio or control thread. */
        if (r->saved == 1 || r->saved % 128 == 0 || r->saved == b->pages) {
            if (fflush(r->file) || sync_file(fileno(r->file))) return storage_error(r, "sync");
            printf("Bank synced %s pages=%u/%u elapsed=%lds\n", r->name, r->saved, b->pages,
                   (long)(seconds() - b->start));
            sync_log();
        }
        b->idle = seconds() + 30;
    }
    return 0;
}

static int collect(struct bank *b, oc_nfs *nfs, const char *token)
{
    for (unsigned i = 0; i < ROLE_COUNT; ++i) {
        struct role *r = &b->role[i];
        snprintf(r->name, sizeof(r->name), "%s.pcm", roles[i]);
#ifdef _WIN32
        int fd = _open(r->name, _O_BINARY | _O_WRONLY | _O_CREAT | _O_EXCL, _S_IREAD | _S_IWRITE);
#else
        int fd = open(r->name, O_WRONLY | O_CREAT | O_EXCL, 0600);
#endif
        if (fd < 0) return storage_error(r, "create");
        r->file = fdopen(fd, "wb");
        if (!r->file) {
            storage_error(r, "open");
            close(fd);
            remove(r->name);
            return -1;
        }
    }
    unsigned attempts = 0;
    while (!expired(b)) {
        int rc = check_index(nfs, token, b->bytes / 4u);
        if (rc == -2) {
            fputs("Bank invalid index\n", stderr);
            return rc;
        }
        if (rc && ++attempts == 1) {
            puts("Bank waiting for index");
            sync_log();
        }
        if (!rc) {
            int complete = 1;
            for (unsigned i = 0; i < ROLE_COUNT; ++i) {
                if (expired(b)) return -1;
                rc = sweep(b, nfs, token, i);
                if (rc < 0) return rc;
                if (rc > 0) complete = 0;
            }
            if (complete && !b->remaining) return 0;
        }
        nanosleep(&retry_pause, NULL);
    }
    return -1;
}

int oc_fetch_bank(const char *local_ip, const char *phone_ip, unsigned mapper_port,
                  const char *token_hex, uint32_t frames)
{
    if (!token_hex || strlen(token_hex) != 64 || strspn(token_hex, "0123456789abcdef") != 64 ||
        strspn(token_hex, "0") == 64 || !frames || frames > MAX_FRAMES) return -2;
    struct bank *b = calloc(1, sizeof(*b));
    if (!b) return -1;
    b->bytes = frames * 4u;
    b->pages = (b->bytes + PAGE_BYTES - 1) / PAGE_BYTES;
    b->remaining = b->pages * ROLE_COUNT;
    b->start = seconds();
    b->idle = b->start + 30;
    b->stop = b->start + 180;
#ifdef OC_LIVE
    b->stop += frames / 96000u;
#endif
    printf("Bank download starting: %u pages per role, %u bytes per role\n", b->pages, b->bytes);
    sync_log();
    int rc = -1;
    while (!expired(b)) {
        oc_nfs *nfs = oc_mount(local_ip, phone_ip, mapper_port);
        if (nfs) {
            puts("Bank mounted, opening PCM files");
            sync_log();
            rc = collect(b, nfs, token_hex);
            oc_unmount(nfs);
            break;
        }
        nanosleep(&retry_pause, NULL);
    }
    unsigned created = 0;
    while (created < ROLE_COUNT && b->role[created].file) {
        struct role *r = &b->role[created++];
        if (fclose(r->file)) rc = storage_error(r, "close");
    }
    printf("Bank result=%d remaining=%u elapsed=%lds\n", rc, b->remaining,
           (long)(seconds() - b->start));
    sync_log();
    if (rc)
        for (unsigned i = 0; i < created; ++i) remove(b->role[i].name);
    free(b);
    return rc;
}
