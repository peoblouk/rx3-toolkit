/* SPDX-License-Identifier: MPL-2.0 */
#ifndef RX3_STEMS_LIVE_H
#define RX3_STEMS_LIVE_H

#include "overcue/sha256.h"

/* Only the mailbox path is shared with the LOAD callbacks, under stems_lock.
   The monitor owns all hashing, ticket I/O and waits. The existing shared
   loader remains the sole thread allocating and publishing resident audio. */
static char stems_live_paths[2][1024];
static char stems_live_session[112];
static pthread_t stems_live_thread;
static int stems_live_started;
static const char stems_live_hex[] = "0123456789abcdef";
/* A compressed file's decoded frame count is known only after conversion. */
#define STEMS_DIRECT_FRAMES 0xffffffffu

struct stems_live_wait {
    char ticket[9 + 48], sha[64];
    unsigned int length, generation, frames, ticks;
    void *reader;
};

static const char *stems_live_label(const char *path)
{
    if (!path || path[0] != '/') return 0;
    const char *base = path;
    unsigned int n = 0;
    while (n < sizeof(stems_live_paths[0]) && path[n]) {
        if (path[n] == '/') base = path + n + 1;
        n++;
    }
    if (n == sizeof(stems_live_paths[0]) || base - path < 9 ||
        memcmp(base - 9, "/OC LINK/", 9)) return 0;
    unsigned int len = n - (unsigned int)(base - path);
    if (len < 5u || len > 52u || memcmp(base + len - 4u, ".wav", 4)) return 0;
    for (unsigned int i = 0; i < len - 4u; i++) {
        char ch = base[i];
        if (!(ch >= 'A' && ch <= 'Z') && !(ch >= 'a' && ch <= 'z') &&
            !(ch >= '0' && ch <= '9') && ch != '_' && ch != '-') return 0;
    }
    return base;
}

/* Restrict automatic transfers to music loaded from either local USB mount.
   The actual path is private binary data, never part of a command or ticket. */
static int stems_live_music(const char *path)
{
    if (!path || path[0] != '/') return 0;
    unsigned int n = 0, dot = 0;
    for (; n < sizeof(stems_live_paths[0]) && path[n]; n++) {
        if ((unsigned char)path[n] < 32u || path[n] == '\\') return 0;
        if (path[n] == '/') {
            if (n && (path[n-1] == '/' || (n >= 2 && !memcmp(path+n-2, "/.", 2)) ||
                      (n >= 3 && !memcmp(path+n-3, "/..", 3)))) return 0;
            dot = 0;
        } else if (path[n] == '.') dot = n;
    }
    if (n == sizeof(stems_live_paths[0]) || !dot || n-dot > 5u ||
        n < 16u || (memcmp(path, "/media/usb1/", 12) && memcmp(path, "/media/usb2/", 12))) return 0;
    char ext[5] = {0};
    for (unsigned int i = dot+1; i < n; i++)
        ext[i-dot-1] = path[i] >= 'A' && path[i] <= 'Z' ? (char)(path[i]+32) : path[i];
    static const char accepted[][5] = {"mp3","wav","wave","aif","aiff","flac","m4a","aac","mp4"};
    for (unsigned int i = 0; i < sizeof(accepted)/sizeof(accepted[0]); i++)
        if (!memcmp(ext, accepted[i], sizeof(ext))) return 1;
    return 0;
}

/* Called only after stems_package_load verified the complete immutable
   allocation, all four entries and their CRCs. Require render.c's exact v3
   manifest rather than searching unconstrained JSON for a matching string. */
static int stems_live_matches(const struct stems_load_request *request,
                              const struct stem_payload *next)
{
    const uint8_t *block = next[0].block;
    const struct rx3_package_header *header = (const void *)block;
    const struct rx3_package_entry *entries = (const void *)(block + 64u);
    int direct = request->live_frames == STEMS_DIRECT_FRAMES;
    if (header->version != 3u || entries[2].size ||
        (direct ? header->frames > 720u*44100u : header->frames != request->live_frames)) return 0;
    for (unsigned int i = 0; i < 2; i++)
        if (next[i].format != (direct ? FORMAT_S16_GAIN : FORMAT_S16) ||
            next[i].pcm_gain != (direct ? 2.0f : 1.0f)) return 0;
    const char *text = (const char *)block + (unsigned int)entries[3].offset;
    static const char prefix[] = "{\"version\":3,\"roles\":[\"vocals\",\"drums\"],\"frames\":";
    static const char middle[] = ",\"sample_rate\":44100,\"channels\":2,\"source_sha256\":\"";
    static const char suffix[] = "\",\"waveform\":null}\n";
    char decimal[10];
    unsigned int n = 0;
    for (uint32_t frames = (uint32_t)header->frames; frames; frames /= 10u)
        decimal[9u - n++] = (char)('0' + frames % 10u);
    if (entries[3].size != sizeof(prefix) + sizeof(middle) + sizeof(suffix) - 3u + n + 64u ||
        memcmp(text, prefix, sizeof(prefix) - 1u)) return 0;
    text += sizeof(prefix) - 1u;
    if (memcmp(text, decimal + 10u - n, n) || memcmp(text + n, middle, sizeof(middle) - 1u)) return 0;
    text += n + sizeof(middle) - 1u;
    return !memcmp(text, request->live_sha, 64u) && !memcmp(text + 64u, suffix, sizeof(suffix) - 1u);
}

static int stems_live_open(unsigned int deck, const char *file, int flags)
{
    char path[128];
    size_t n = str_length(stems_live_session), len = str_length(file);
    memcpy(path, stems_live_session, n);
    path[n++] = '/';
    memcpy(path + n, file, len);
    path[n + len] = (char)('1' + deck);
    path[n + len + 1u] = 0;
    return open(path, flags, 0600);
}

static int stems_live_request(unsigned int deck, const struct stems_live_wait *wait)
{
    /* Bind the selected file before the worker can serve any AAC. A second
       volume can contain a different track with exactly the same label. */
    if (wait) {
        int id = stems_live_open(deck, "identity", O_WRONLY | O_CREAT | O_TRUNC);
        if (id < 0) return 0;
        int saved = write(id, wait->sha, 64u) == 64;
        if (close(id) || !saved) return 0;
    }
    int fd = stems_live_open(deck, "request", O_WRONLY | O_CREAT | O_TRUNC);
    if (fd < 0) return 0;
    int ok = !wait || write(fd, wait->ticket, wait->length) == (ssize_t)wait->length;
    return close(fd) == 0 && ok;
}

static int stems_live_current(unsigned int deck, const struct stems_live_wait *wait)
{
    return __atomic_load_n(&stems_callbacks_enabled, __ATOMIC_SEQ_CST) &&
        __atomic_load_n(&stems_decks[deck].generation, __ATOMIC_SEQ_CST) == wait->generation;
}

static int stems_live_hash(unsigned int deck, struct stems_live_wait *wait, const char *path)
{
    int fd = open(path, O_RDONLY);
    if (fd < 0) return 0;
    struct oc_sha hash;
    oc_sha_init(&hash);
    off_t size = lseek(fd, 0, SEEK_END);
    int direct = !stems_live_label(path);
    int ok = size > 44 && size <= 512 * 1024 * 1024 &&
             (direct || (size <= 44 + 150 * 44100 * 4 && !((size - 44) % 4))) &&
             lseek(fd, 0, SEEK_SET) == 0;
    uint8_t data[8192], digest[32];
    while (ok && hash.bytes < (uint64_t)size) {
        ssize_t got = read(fd, data, sizeof(data));
        if (got <= 0 || !stems_live_current(deck, wait)) ok = 0;
        else oc_sha_add(&hash, data, (unsigned int)got);
    }
    close(fd);
    if (!ok || hash.bytes != (uint64_t)size) return 0;
    wait->frames = direct ? STEMS_DIRECT_FRAMES : (unsigned int)(size - 44) / 4u;
    oc_sha_end(&hash, digest);
    for (unsigned int i = 0; i < 32u; i++) {
        wait->sha[2u*i] = stems_live_hex[digest[i] >> 4];
        wait->sha[2u*i + 1u] = stems_live_hex[digest[i] & 15u];
    }
    return 1;
}

static int stems_live_done(unsigned int deck, const struct stems_live_wait *wait)
{
    int fd = stems_live_open(deck, "done", O_RDONLY);
    if (fd < 0) return 0;
    char reply[sizeof(wait->ticket) + 2u];
    ssize_t n = read(fd, reply, sizeof(reply));
    close(fd);
    if (n == (ssize_t)wait->length && !memcmp(reply, wait->ticket, wait->length)) return 1;
    if (n == (ssize_t)wait->length + 1 && reply[0] == '!' &&
        !memcmp(reply + 1, wait->ticket, wait->length)) return -1;
    return 0;
}

/* A full loader queue can be retried on the next monitor tick. An existing
   job may also pick up this request between the unlock and submit calls. */
static int stems_live_enqueue(unsigned int deck, const struct stems_live_wait *wait)
{
    int fd = stems_live_open(deck, "ready", O_RDONLY);
    if (fd < 0) return -1;
    if (stems_live_done(deck, wait) != 1) { close(fd); return -1; }
    struct stems_load_request *request = mmap(0, 4096u, PROT_READ | PROT_WRITE,
        MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (request == MAP_FAILED) { close(fd); return -1; }
    struct stems_deck_context *context = &stems_decks[deck];
    request->context = context;
    request->reader = wait->reader;
    request->generation = wait->generation;
    request->fds[0] = fd;
    request->fds[1] = request->fds[2] = -1;
    request->live_frames = wait->frames;
    memcpy(request->live_sha, wait->sha, 64u);
    stems_lock();
    if (!stems_live_current(deck, wait) || context->reader != wait->reader ||
        context->payload_count || stems_pending_loads[deck]) {
        stems_unlock();
        stems_release_request(request);
        return -1;
    }
    stems_pending_loads[deck] = request;
    stems_unlock();
    const struct rx3_load_job job = {stems_load_pending, 0, 0};
    if (framework->loader->submit(&stems_decks, &job)) return 1;
    stems_lock();
    int retry = stems_live_current(deck, wait) && stems_pending_loads[deck] == request;
    if (retry) stems_pending_loads[deck] = 0;
    stems_unlock();
    if (retry) stems_release_request(request);
    return !retry;
}

static void stems_live_tick(unsigned int deck, struct stems_live_wait *wait)
{
    struct stems_deck_context *context = &stems_decks[deck];
    if (wait->length && !stems_live_current(deck, wait)) {
        stems_live_request(deck, 0);
        wait->length = 0;
    }
    if (!wait->length) {
        char path[1024];
        stems_lock();
        if (!stems_live_paths[deck][0]) { stems_unlock(); return; }
        memcpy(path, stems_live_paths[deck], sizeof(path));
        stems_live_paths[deck][0] = 0;
        wait->generation = __atomic_load_n(&context->generation, __ATOMIC_SEQ_CST);
        wait->reader = context->reader;
        stems_unlock();
        const char *label = stems_live_label(path);
        if (!label) {
            if (!stems_live_music(path)) goto fail;
            int fd = stems_live_open(deck, "path", O_WRONLY | O_CREAT | O_TRUNC);
            if (fd < 0) goto fail;
            size_t len = str_length(path);
            int saved = write(fd, path, len) == (ssize_t)len;
            if (close(fd) || !saved) goto fail;
        }
        if (!stems_live_hash(deck, wait, path)) goto fail;
        for (unsigned int i = 0; i < 8u; i++)
            wait->ticket[i] = stems_live_hex[(wait->generation >> (28u - 4u * i)) & 15u];
        wait->ticket[8] = ' ';
        wait->length = 9u + (label ? (unsigned int)str_length(label) - 4u : 5u);
        memcpy(wait->ticket + 9, label ? label : "@file", wait->length - 9u);
        wait->ticks = 18000u; /* Two long queued tracks, 200 ms ticks. */
        if (!stems_live_current(deck, wait) || !stems_live_request(deck, wait)) goto fail;
        log_number("OverCue: requested deck ", deck + 1u);
    }
    int result = stems_live_done(deck, wait);
    if (result > 0) result = stems_live_enqueue(deck, wait);
    if (result > 0) {
        stems_live_request(deck, 0);
        wait->length = 0;
        return;
    }
    if (!result && --wait->ticks) return;
fail:
    stems_live_request(deck, 0);
    wait->length = 0;
    stems_lock();
    if (stems_live_current(deck, wait) && context->reader == wait->reader) {
        __atomic_store_n(&context->armed, 0, __ATOMIC_SEQ_CST);
        __atomic_store_n(&context->status, 3u, __ATOMIC_SEQ_CST);
        __atomic_store_n(&context->selection, 0u, __ATOMIC_SEQ_CST);
        log_number("OverCue: request failed for deck ", deck + 1u);
    }
    stems_unlock();
}

static void *stems_live_monitor(void *unused)
{
    (void)unused;
    struct stems_live_wait waits[2] = {0};
    while (__atomic_load_n(&stems_callbacks_enabled, __ATOMIC_SEQ_CST)) {
        for (unsigned int i = 0; i < 2u; i++) stems_live_tick(i, &waits[i]);
        usleep(200000u);
    }
    for (unsigned int i = 0; i < 2u; i++) stems_live_request(i, 0);
    return 0;
}

static void stems_live_start(void)
{
    const char *dir = getenv("RX3_OC_SESSION");
    if (!dir || dir[0] != '/' || str_length(dir) >= sizeof(stems_live_session)) return;
    memcpy(stems_live_session, dir, str_length(dir) + 1u);
    memset(stems_live_paths, 0, sizeof(stems_live_paths));
    stems_live_started = !pthread_create(&stems_live_thread, 0, stems_live_monitor, 0);
    if (!stems_live_started) log_line("OverCue: monitor unavailable");
}

static void stems_live_stop(void)
{
    if (stems_live_started) pthread_join(stems_live_thread, 0);
    stems_live_started = 0;
}

#endif /* RX3_STEMS_LIVE_H */
