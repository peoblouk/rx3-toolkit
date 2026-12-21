/* SPDX-License-Identifier: MPL-2.0 */
#include "../core/api/rx3_module_api.h"
#include "ring.h"

static struct audio_ring *ring;
static const struct rx3_audio_service *service;
_Static_assert(sizeof(struct rx3_stereo) == sizeof(ring->samples[0]), "master layout");

static void master(struct rx3_stereo *output, unsigned int frames)
{
    audio_capture(ring, output, frames);
}

static void format(unsigned int rate)
{
    if (ring && rate) audio_store(&ring->rate, rate);
}

static int configured(void)
{
    const char *dir = getenv("RX3_AUDIO_DIR");
    return dir && *dir;
}

static int attach(const struct rx3_services *api)
{
    char path[256];
    const char *dir = getenv("RX3_AUDIO_DIR");
    unsigned int n = 0;
    if (!api->audio || !dir || !*dir) return 0;
    while (*dir) {
        if (n >= sizeof(path) - sizeof("/ring")) return 0;
        path[n++] = *dir++;
    }
    memcpy(path + n, "/ring", sizeof("/ring"));
    /* Allocate on the RAM filesystem before attaching the callback. Refuse
     * an existing file in case the launcher reuses a stale directory. */
    const int read_write = 2, exclusive = 0200, shared = 1;
    int fd = open(path, read_write | O_CREAT | exclusive, 0600);
    if (fd < 0) return 0;
    static const char zero[4096];
    for (n = sizeof(*ring); n;) {
        unsigned int bytes = n < sizeof(zero) ? n : sizeof(zero);
        if (write(fd, zero, bytes) != (ssize_t)bytes) {
            close(fd);
            return 0;
        }
        n -= bytes;
    }
    void *p = mmap(0, sizeof(*ring), PROT_READ | PROT_WRITE, shared, fd, 0);
    close(fd);
    if (p == MAP_FAILED) return 0;
    ring = p;
    memset(ring, 0, sizeof(*ring));
    format(44100u);
    if (!api->audio->claim_master(&ring, master)) return 0;
    service = api->audio;
    audio_store(&ring->ready, AUDIO_READY);
    return 1;
}

static void stop(void)
{
    if (!ring) return;
    audio_store(&ring->ready, 0u);
    if (service) service->release_master(&ring);
    service = 0;
    munmap(ring, sizeof(*ring));
    ring = 0;
}

static int start(const struct rx3_services *api)
{
    /* A failed descriptor start rolls back the entire composition. Leave
       the optional monitor dormant if its hook or buffer is unavailable. */
    if (!attach(api)) {
        stop();
        api->log_line("audio-link: master unavailable, monitor disabled");
    }
    return 1;
}

const struct rx3_module rx3_audio_link_module = {
    .version = RX3_MODULE_API_VERSION, .size = sizeof(struct rx3_module),
    .name = "audio-link", .configured = configured,
    .start = start, .stop = stop, .audio_started = format
};
