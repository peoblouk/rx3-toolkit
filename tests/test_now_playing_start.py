# SPDX-License-Identifier: MPL-2.0
"""Exercise the real startup function with simulated firmware services."""
import pathlib
import shutil
import subprocess
import tempfile
import unittest


class NowPlayingStartTests(unittest.TestCase):
    def test_reader_and_player_load_in_either_order(self):
        from tests.test_runtime_transitions import function
        compiler = shutil.which('gcc') or shutil.which('clang')
        if not compiler:
            self.skipTest('native C compiler required')
        folder = pathlib.Path(__file__).resolve().parents[1] / 'mod/modules/now-playing'
        feature = folder / 'rx3_now_playing_feature.h'
        code = feature.read_text(encoding='utf-8')
        body = r'''
#include <assert.h>
#include <stdint.h>
#include <string.h>
#include <sys/types.h>
#include "rx3_now_playing_decl.h"
struct rx3_stereo;
static unsigned now_playing_callbacks;
static int original_now_playing_load(void *p, const void *m) { return p && m; }
static void now_playing_signal(unsigned mask) { assert(mask == 1); }
static void now_playing_signal_analysis(unsigned mask) { assert(mask == 1); }
static void now_playing_clear_phrase_map(unsigned deck) { assert(deck == 0); }
'''
        body += code[code.index('struct now_playing_deck {'):code.index('static struct installed_hook')]
        body += code[code.index('static struct now_playing_deck now_playing_decks'):code.index('static volatile unsigned int now_playing_pending')]
        body += '\n'.join(function(feature, name) for name in (
            'now_playing_index', 'hooked_now_playing_load',
            'now_playing_feature_track_will_load', 'now_playing_observe_stream'))
        body += r'''
int main(void) {
    uint8_t player[64] = {0}, music[512] = {0}, reader;
    player[NOW_PLAYING_PLAYER_CHANNEL] = 1;
    music[NOW_PLAYING_MUSIC_ID] = 101;
    music[NOW_PLAYING_MUSIC_TITLE] = 'N';
    struct now_playing_deck *deck = now_playing_decks;
    assert(hooked_now_playing_load(player, music));
    now_playing_feature_track_will_load(0, &reader, 0);
    assert(deck->loaded && deck->track_id == 101 && deck->title[0] == 'N');
    deck->reader = &reader;
    now_playing_observe_stream(0, &reader, 44100, 0, 64);
    assert(now_playing_positions[0].frame == 44100);
    uint32_t first = deck->load_id;
    now_playing_feature_track_will_load(0, &reader, 0);
    now_playing_observe_stream(0, &reader, 88200, 0, 64);
    assert(now_playing_positions[0].frame == -1 && deck->load_id != first);
    music[NOW_PLAYING_MUSIC_ID] = 102;
    assert(hooked_now_playing_load(player, music));
    assert(deck->loaded && deck->track_id == 102 && !(deck->revision & 1));
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            exe = pathlib.Path(tmp) / 'order.exe'
            subprocess.run([compiler, '-I', str(folder), '-x', 'c', '-', '-o', str(exe)],
                           input=body, text=True, check=True)
            subprocess.run([str(exe)], check=True)

    def test_track_callback_detection_tracks_active_modules(self):
        compiler = shutil.which('gcc') or shutil.which('clang')
        if not compiler:
            self.skipTest('native C compiler required')
        modules = (pathlib.Path(__file__).resolve().parents[1] /
                   'mod/modules/core/runtime/rx3_modules.c').read_text(encoding='utf-8')
        start = modules.index('int rx3_modules_uses_track_load(void)')
        function = modules[start:]
        harness = r'''
#include <assert.h>
#define RX3_MODULE_LIMIT 32u
struct module { void (*track_will_load)(void); void (*track_did_load)(void); };
static void callback(void) {}
static struct module no_callbacks = {0, 0}, before = {callback, 0}, after = {0, callback};
static const struct module *rx3_bundle[] = {&no_callbacks, &before, &after};
static unsigned int rx3_bundle_count = 3;
static unsigned char active[RX3_MODULE_LIMIT];
'''
        checks = r'''
int main(void) {
    active[0]=1; assert(!rx3_modules_uses_track_load());
    active[1]=1; assert(rx3_modules_uses_track_load());
    active[1]=0; active[2]=1; assert(rx3_modules_uses_track_load());
    active[2]=0; assert(!rx3_modules_uses_track_load());
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as temporary:
            source = pathlib.Path(temporary) / 'track.c'
            binary = pathlib.Path(temporary) / 'track.exe'
            source.write_text(harness + function + checks, encoding='utf-8')
            subprocess.run([compiler, '-std=c11', str(source), '-o', str(binary)],
                           check=True, capture_output=True, text=True)
            subprocess.run([str(binary)], check=True, capture_output=True, text=True)

    def test_audio_observer_is_optional(self):
        compiler = shutil.which('gcc') or shutil.which('clang')
        if not compiler:
            self.skipTest('native C compiler required')
        feature = (pathlib.Path(__file__).resolve().parents[1] /
                   'mod/modules/now-playing/rx3_now_playing_feature.h').read_text(encoding='utf-8')
        start = feature.index('static int now_playing_feature_install(void)')
        end = feature.index('\n#endif /* RX3_NOW_PLAYING_FEATURE_H */', start)
        harness = r'''
#include <assert.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#define memcmp(a,b,n) 0
#define NOW_PLAYING_CURRENT_TRACK 1
#define NOW_PLAYING_PLAY_MODE 1
#define NOW_PLAYING_PLAY_BPM 1
#define NOW_PLAYING_PLAY_TEMPO 1
#define NOW_PLAYING_ON_AIR 1
#define NOW_PLAYING_TITLE_LITERALS 1
#define NOW_PLAYING_STATUS_UPDATED 1
#define NOW_PLAYING_LOAD_TRACK 1
#define NOW_PLAYING_UNLOAD_RESULT 1
#define NOW_PLAYING_MIXER_ON_AIR_UPDATE 1
#define NOW_PLAYING_AF_UNIX 1
#define NOW_PLAYING_AF_INET 2
#define NOW_PLAYING_DGRAM 1
#define NOW_PLAYING_NONBLOCK 2
#define NOW_PLAYING_SOL_SOCKET 1
#define NOW_PLAYING_SO_BROADCAST 1
static char now_playing_current_track_guard[8], now_playing_play_mode_guard[8],
 now_playing_play_bpm_guard[8], now_playing_play_tempo_guard[8], now_playing_on_air_guard[8],
 now_playing_title_literals_guard[8], now_playing_status_guard[8], now_playing_load_guard[8],
 now_playing_unload_guard[8], now_playing_mixer_guard[8];
typedef void (*now_playing_status_fn)(void);
typedef void (*now_playing_load_fn)(void);
typedef void (*now_playing_unload_fn)(void);
typedef void (*now_playing_mixer_fn)(void);
static now_playing_status_fn original_now_playing_status;
static now_playing_load_fn original_now_playing_load;
static now_playing_unload_fn original_now_playing_unload;
static now_playing_mixer_fn original_now_playing_mixer;
static void hooked_now_playing_status(void) {} static void hooked_now_playing_load(void) {}
static void hooked_now_playing_unload(void) {} static void hooked_now_playing_mixer(void) {}
static int now_playing_status_hook, now_playing_load_hook, now_playing_unload_hook, now_playing_mixer_hook;
static int now_playing_decks, now_playing_loader_claimed, now_playing_screen_title;
static int now_playing_wake[2], now_playing_socket, now_playing_running, now_playing_thread;
static int now_playing_thread_started, now_playing_observer_registered;
static uint32_t now_playing_session_id, now_playing_session_sequence;
static int observer_result, observer_calls, worker_calls, warning_calls;
static unsigned now_playing_ms(void) { return 100; }
static void now_playing_observe_stream(void) {}
static void *now_playing_worker(void *p) { return p; }
static int fake_socketpair(int a,int b,int c,int *d) { (void)a;(void)b;(void)c; d[0]=1; d[1]=2; return 0; }
static int fake_socket(int a,int b,int c) { (void)a;(void)b;(void)c; return 3; }
static int fake_setsockopt(int a,int b,int c,const void *d,unsigned long e) { (void)a;(void)b;(void)c;(void)d;(void)e; return 0; }
static int fake_thread(int *t,void *a,void *(*f)(void *),void *p) { (void)t;(void)a;(void)f;(void)p; worker_calls++; return 0; }
#define socketpair fake_socketpair
#define socket fake_socket
#define setsockopt fake_setsockopt
#define pthread_create fake_thread
static int claim(const void *p) { (void)p; return 1; }
static int submit(void) { return 1; } static void release(void) {}
static int observe(const void *p, void (*f)(void)) { (void)p;(void)f; observer_calls++; return observer_result; }
static void stop(const void *p) { (void)p; }
static void log_line(const char *s) { if (strstr(s,"observer unavailable")) warning_calls++; }
static void *install(void *h,unsigned long a,const void *g,void *r,void **o) { (void)h;(void)a;(void)g; *o=r; return r; }
static struct loader { int (*claim)(const void *); int (*submit)(void); void (*release)(void); } loader = {claim,submit,release};
static struct audio { int (*observe_deck_stream)(const void *,void (*)(void)); void (*stop_observing_deck_stream)(const void *); } audio = {observe,stop};
static struct services { struct loader *loader; struct audio *audio; void (*log_line)(const char *); void *(*install_hook)(void *,unsigned long,const void *,void *,void **); } services = {&loader,&audio,log_line,install};
static struct services *framework = &services;
'''
        checks = r'''
int main(void) {
    services.audio=0;
    assert(now_playing_feature_install() && worker_calls==1 && warning_calls==1 && !observer_calls && !now_playing_observer_registered);
    services.audio=&audio; observer_result=0;
    assert(now_playing_feature_install() && worker_calls==2 && warning_calls==2 && observer_calls==1 && !now_playing_observer_registered);
    observer_result=1;
    assert(now_playing_feature_install() && worker_calls==3 && warning_calls==2 && observer_calls==2 && now_playing_observer_registered);
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as temporary:
            source = pathlib.Path(temporary) / 'start.c'
            binary = pathlib.Path(temporary) / 'start.exe'
            source.write_text(harness + feature[start:end] + checks, encoding='utf-8')
            subprocess.run([compiler, '-std=c11', '-O0', str(source), '-o', str(binary)],
                           check=True, capture_output=True, text=True)
            subprocess.run([str(binary)], check=True, capture_output=True, text=True)
