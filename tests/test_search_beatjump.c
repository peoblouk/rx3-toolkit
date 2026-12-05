/* SPDX-License-Identifier: MPL-2.0 */
#define RX3_PLATFORM_H
#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

extern int usleep(unsigned int);
#define RX3_SEARCH_BEATJUMP_TEST
#include "../mod/modules/search-beatjump/rx3_search_beatjump_module.c"

struct fake_hook {
    unsigned long address;
    unsigned int detached;
};

static struct fake_hook records[2];
static unsigned int install_calls, detach_calls, release_calls;
static unsigned long fail_install_address, fail_detach_address;
static unsigned int enabled_result = 1, enabled_calls, play_calls, original_calls;
static unsigned int last_channel, last_jump;
static void *last_replacement[2];

static int original_rev(void *player, const void *input)
{
    (void)player;
    (void)input;
    original_calls++;
    return 71;
}

static int original_fwd(void *player, const void *input)
{
    (void)player;
    (void)input;
    original_calls++;
    return 81;
}

int rx3_search_test_beat_jump_enabled(void *player, unsigned int channel,
                                      unsigned int jump)
{
    assert(player == 0);
    enabled_calls++;
    last_channel = channel;
    last_jump = jump;
    return (int)enabled_result;
}

void rx3_search_test_play_beat_jump(void *player, unsigned int channel,
                                    unsigned int jump)
{
    assert(player == 0);
    play_calls++;
    last_channel = channel;
    last_jump = jump;
}

static void *fake_install(struct installed_hook *handle, unsigned long address,
                          const uint8_t guard[8], void *replacement,
                          void **published)
{
    assert(install_calls < 2u);
    unsigned int index = install_calls++;
    assert(address == (index ? ON_KEY_SEARCH_FWD : ON_KEY_SEARCH_REV));
    assert(memcmp(guard, search_key_guard, sizeof(search_key_guard)) == 0);
    if (address == fail_install_address) return 0;
    records[index].address = address;
    handle->record = (struct hook_record *)&records[index];
    *published = index ? (void *)original_fwd : (void *)original_rev;
    last_replacement[index] = replacement;
    return *published;
}

static int fake_detach(struct installed_hook *handle)
{
    detach_calls++;
    if (!handle->record) return 1;
    struct fake_hook *record = (struct fake_hook *)handle->record;
    if (record->address == fail_detach_address) return 0;
    record->detached = 1;
    return 1;
}

static int fake_release(struct installed_hook *handle)
{
    release_calls++;
    if (!handle->record) return 1;
    struct fake_hook *record = (struct fake_hook *)handle->record;
    if (!record->detached) return 0;
    handle->record = 0;
    return 1;
}

static void fake_log(const char *message) { assert(message && message[0]); }
int usleep(unsigned int usec) { (void)usec; return 0; }

static const struct rx3_services services = {
    .install_hook = fake_install,
    .detach_hook = fake_detach,
    .release_hook = fake_release,
    .log_line = fake_log
};

static int call_replacement(void *replacement, void *player, const void *input)
{
    on_key_pad_fn callback = (on_key_pad_fn)replacement;
    return callback(player, input);
}

static void set_input(uint8_t *player, uint8_t *input, unsigned int deck,
                      uint32_t status, unsigned int phase)
{
    memset(player, 0, 0x68u);
    memset(input, 0, 0x10u);
    memcpy(player + 0x64u, &status, sizeof(status));
    player[0x26u] = (uint8_t)deck;
    input[0x0bu] = (uint8_t)phase;
}

static void assert_cleanup(void)
{
    stop();
    assert(search_beatjump_state == SEARCH_BEATJUMP_OFF);
    assert(!search_rev_hook.record && !search_fwd_hook.record);
}

int main(int argc, char **argv)
{
    assert(argc == 2);
    const char *scenario = argv[1];
    uint8_t player[0x68u], input[0x10u];
    set_input(player, input, 0u, 0u, 0u);

    if (!strcmp(scenario, "disabled")) {
        assert(!configured());
        assert(start(&services));
        assert(install_calls == 0u);
        stop();
        return 0;
    }

    assert(configured());
    if (!strcmp(scenario, "first-failure")) {
        fail_install_address = ON_KEY_SEARCH_REV;
        assert(start(&services));
        assert(install_calls == 1u);
        assert(search_beatjump_state == SEARCH_BEATJUMP_OFF);
        assert_cleanup();
        return 0;
    }

    if (!strcmp(scenario, "second-failure") ||
        !strcmp(scenario, "rollback-failure")) {
        fail_install_address = ON_KEY_SEARCH_FWD;
        if (!strcmp(scenario, "rollback-failure"))
            fail_detach_address = ON_KEY_SEARCH_REV;
        assert(start(&services));
        assert(install_calls == 2u);
        if (!strcmp(scenario, "second-failure")) {
            assert(search_beatjump_state == SEARCH_BEATJUMP_OFF);
            assert(release_calls == 2u);
            assert_cleanup();
            return 0;
        }
        assert(search_beatjump_state == SEARCH_BEATJUMP_FAILED);
        assert(release_calls == 0u);
        assert(call_replacement(last_replacement[0], player, input) == 0);
        assert(play_calls == 0u && original_calls == 0u);
        fail_detach_address = 0;
        assert_cleanup();
        return 0;
    }

    assert(!strcmp(scenario, "active") ||
           !strcmp(scenario, "stop-failure"));
    assert(start(&services));
    assert(search_beatjump_state == SEARCH_BEATJUMP_ACTIVE);
    assert(install_calls == 2u);

    assert(call_replacement(last_replacement[0], player, input) == 1);
    assert(play_calls == 1u && last_channel == 0u && last_jump == 7u);

    set_input(player, input, 2u, 0u, 0u);
    assert(call_replacement(last_replacement[1], player, input) == 1);
    assert(play_calls == 2u && last_channel == 1u && last_jump == 8u);

    unsigned int previous_enabled = enabled_calls;
    for (unsigned int phase = 1; phase <= 2; phase++) {
        set_input(player, input, 0u, 0u, phase);
        assert(call_replacement(last_replacement[0], player, input) == 0);
        assert(call_replacement(last_replacement[1], player, input) == 0);
    }
    assert(play_calls == 2u && enabled_calls == previous_enabled);
    assert(original_calls == 0u);

    set_input(player, input, 0u, 0u, 0u);
    enabled_result = 0;
    assert(call_replacement(last_replacement[0], player, input) == 1);
    assert(play_calls == 2u);
    enabled_result = 1;

    set_input(player, input, 0u, 2u, 0u);
    assert(call_replacement(last_replacement[0], player, input) == 0);
    assert(play_calls == 2u);

    assert(call_replacement(last_replacement[0], 0, input) == 71);
    assert(call_replacement(last_replacement[1], player, 0) == 81);
    assert(original_calls == 2u);

    if (!strcmp(scenario, "stop-failure")) {
        fail_detach_address = ON_KEY_SEARCH_FWD;
        stop();
        assert(search_beatjump_state == SEARCH_BEATJUMP_FAILED);
        assert(release_calls == 0u);
        fail_detach_address = 0;
        assert_cleanup();
    } else {
        assert_cleanup();
        assert(detach_calls == 2u && release_calls == 2u);
    }
    return 0;
}
