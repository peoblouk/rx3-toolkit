/* SPDX-License-Identifier: MPL-2.0 */
#include "../core/api/rx3_module_api.h"

#define ON_KEY_SEARCH_REV 0x00304908u
#define ON_KEY_SEARCH_FWD 0x00304bb0u
#define DJ_IS_BEAT_JUMP_ENABLE 0x00049da8u
#define DJ_PLAY_BEAT_JUMP 0x00049ae0u

typedef int (*on_key_pad_fn)(void *, const void *);
typedef int (*beat_jump_enabled_fn)(void *, unsigned int, unsigned int);
typedef void (*play_beat_jump_fn)(void *, unsigned int, unsigned int);

enum search_beatjump_state {
    SEARCH_BEATJUMP_OFF,
    SEARCH_BEATJUMP_INSTALLING,
    SEARCH_BEATJUMP_ACTIVE,
    SEARCH_BEATJUMP_STOPPING,
    SEARCH_BEATJUMP_FAILED
};

static const struct rx3_services *framework;
static struct installed_hook search_rev_hook, search_fwd_hook;
static on_key_pad_fn original_search_rev, original_search_fwd;
static unsigned int search_beatjump_state, search_beatjump_callbacks;

static const uint8_t search_key_guard[8] = {
    0x70, 0x40, 0x2d, 0xe9, 0x00, 0x40, 0xa0, 0xe1
};

static int configured(void)
{
    const char *value = getenv("RX3_SEARCH_BEATJUMP");
    return value && value[0] == '1';
}

#ifdef RX3_SEARCH_BEATJUMP_TEST
int rx3_search_test_beat_jump_enabled(void *, unsigned int, unsigned int);
void rx3_search_test_play_beat_jump(void *, unsigned int, unsigned int);
#define native_beat_jump_enabled(player, deck, jump) \
    rx3_search_test_beat_jump_enabled(player, deck, jump)
#define native_play_beat_jump(player, deck, jump) \
    rx3_search_test_play_beat_jump(player, deck, jump)
#else
static int native_beat_jump_enabled(void *player, unsigned int channel,
                                    unsigned int jump)
{
    return ((beat_jump_enabled_fn)DJ_IS_BEAT_JUMP_ENABLE)(player, channel,
                                                          jump);
}

static void native_play_beat_jump(void *player, unsigned int channel,
                                  unsigned int jump)
{
    ((play_beat_jump_fn)DJ_PLAY_BEAT_JUMP)(player, channel, jump);
}
#endif

static int original_search(on_key_pad_fn original, void *player,
                           const void *input)
{
    return original ? original(player, input) : 0;
}

static int search_beatjump(void *player, const void *input,
                           unsigned int jump, on_key_pad_fn original)
{
    __atomic_add_fetch(&search_beatjump_callbacks, 1u, __ATOMIC_SEQ_CST);
    unsigned int state = __atomic_load_n(&search_beatjump_state,
                                         __ATOMIC_SEQ_CST);
    int result = 0;

    if (!player || !input) {
        result = original_search(original, player, input);
        goto done;
    }

    if (state != SEARCH_BEATJUMP_ACTIVE) {
        if (state == SEARCH_BEATJUMP_OFF)
            result = original_search(original, player, input);
        goto done;
    }

    if (*(const uint32_t *)((const uint8_t *)player + 0x64u) == 2u)
        goto done;
    if ((*(const uint8_t *)((const uint8_t *)input + 0x0bu) & 0x0fu) != 0u)
        goto done;

    /* DjEngineIF::EnPlayerChannel is zero-based: deck 1 = 0, deck 2 = 1. */
    unsigned int channel =
        *(const uint8_t *)((const uint8_t *)player + 0x26u) == 2u ? 1u : 0u;
    if (native_beat_jump_enabled(0, channel, jump))
        native_play_beat_jump(0, channel, jump);
    result = 1;

done:
    __atomic_sub_fetch(&search_beatjump_callbacks, 1u, __ATOMIC_SEQ_CST);
    return result;
}

static int hooked_search_rev(void *player, const void *input)
{
    return search_beatjump(player, input, 7u, original_search_rev);
}

static int hooked_search_fwd(void *player, const void *input)
{
    return search_beatjump(player, input, 8u, original_search_fwd);
}

static int remove_search_hooks(void)
{
    if (!framework) return 1;

    int rev_detached = framework->detach_hook(&search_rev_hook);
    int fwd_detached = framework->detach_hook(&search_fwd_hook);
    if (!rev_detached || !fwd_detached) {
        __atomic_store_n(&search_beatjump_state, SEARCH_BEATJUMP_FAILED,
                         __ATOMIC_SEQ_CST);
        framework->log_line("SEARCH Beat Jump cleanup failed: hook retained");
        return 0;
    }

    while (__atomic_load_n(&search_beatjump_callbacks, __ATOMIC_SEQ_CST))
        usleep(1000u);

    int rev_released = framework->release_hook(&search_rev_hook);
    int fwd_released = framework->release_hook(&search_fwd_hook);
    if (!rev_released || !fwd_released) {
        __atomic_store_n(&search_beatjump_state, SEARCH_BEATJUMP_FAILED,
                         __ATOMIC_SEQ_CST);
        framework->log_line("SEARCH Beat Jump cleanup failed: trampoline retained");
        return 0;
    }

    original_search_rev = 0;
    original_search_fwd = 0;
    return 1;
}

static int start(const struct rx3_services *services)
{
    if (!configured()) return 1;

    framework = services;
    __atomic_store_n(&search_beatjump_state, SEARCH_BEATJUMP_INSTALLING,
                     __ATOMIC_SEQ_CST);
    original_search_rev = (on_key_pad_fn)framework->install_hook(
        &search_rev_hook, ON_KEY_SEARCH_REV, search_key_guard,
        (void *)hooked_search_rev, (void **)&original_search_rev);
    if (!original_search_rev) {
        __atomic_store_n(&search_beatjump_state, SEARCH_BEATJUMP_OFF,
                         __ATOMIC_SEQ_CST);
        framework->log_line("SEARCH Beat Jump disabled: reverse hook guard rejected");
        framework = 0;
        return 1;
    }

    original_search_fwd = (on_key_pad_fn)framework->install_hook(
        &search_fwd_hook, ON_KEY_SEARCH_FWD, search_key_guard,
        (void *)hooked_search_fwd, (void **)&original_search_fwd);
    if (!original_search_fwd) {
        __atomic_store_n(&search_beatjump_state, SEARCH_BEATJUMP_STOPPING,
                         __ATOMIC_SEQ_CST);
        if (remove_search_hooks()) {
            __atomic_store_n(&search_beatjump_state, SEARCH_BEATJUMP_OFF,
                             __ATOMIC_SEQ_CST);
            framework->log_line("SEARCH Beat Jump disabled: forward hook guard rejected");
            framework = 0;
        }
        return 1;
    }

    __atomic_store_n(&search_beatjump_state, SEARCH_BEATJUMP_ACTIVE,
                     __ATOMIC_SEQ_CST);
    framework->log_line("SEARCH Beat Jump active: -4/+4 beats");
    return 1;
}

static void stop(void)
{
    if (!framework) return;
    __atomic_store_n(&search_beatjump_state, SEARCH_BEATJUMP_STOPPING,
                     __ATOMIC_SEQ_CST);
    if (remove_search_hooks()) {
        __atomic_store_n(&search_beatjump_state, SEARCH_BEATJUMP_OFF,
                         __ATOMIC_SEQ_CST);
        framework = 0;
    }
}

const struct rx3_module rx3_search_beatjump_module = {
    .version = RX3_MODULE_API_VERSION,
    .size = sizeof(struct rx3_module),
    .name = "search-beatjump",
    .configured = configured,
    .start = start,
    .stop = stop
};
