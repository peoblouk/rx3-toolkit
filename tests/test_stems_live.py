# SPDX-License-Identifier: MPL-2.0
"""Drive the live mailbox and the actual resident loader without a phone."""
import hashlib
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
import zlib

from app.stems import package, stem
from tests.test_extracted_modules import MOCKS, MODULES


def fixture(directory, direct=False):
    songs = directory / "OC LINK"
    songs.mkdir()
    frames = 4410
    for label, sample in [("Live_A", 0), ("Live_B", 1)]:
        with wave.open(str(songs / (label + ".wav")), "wb") as w:
            w.setparams((2, 2, 44100, frames, "NONE", "none"))
            w.writeframes(bytes([sample]) * (frames * 4))
    digest = hashlib.sha256((songs / "Live_A.wav").read_bytes()).hexdigest()
    manifest = json.dumps(dict(version=3, roles=["vocals", "drums"], frames=frames,
                               sample_rate=44100, channels=2, source_sha256=digest, waveform=None),
                          separators=(",", ":")).encode() + b"\n"
    if direct:
        # Container size is unrelated to decoded frame count.
        original = b"ID3" + bytes(730)
        (directory / "track.mp3").write_bytes(original)
        manifest = manifest.replace(digest.encode(), hashlib.sha256(original).hexdigest().encode())
    gain = struct.pack("<f", 2.) + bytes(28) if direct else bytes(32)
    pcm = stem.HEADER.pack(stem.MAGIC, 44100, 2, 3 if direct else 2, 64, frames, gain) + bytes(frames * 4)
    entries, data = bytearray(), bytearray()
    for kind, role, name, part in [(1, 2, b"vocals", pcm), (1, 4, b"drums", pcm),
                                   (2, 0, b"waveform", b""), (3, 0, b"manifest", manifest)]:
        entries.extend(package.ENTRY.pack(kind, role, 320 + len(data), len(part), zlib.crc32(part), 0, name))
        data.extend(part)
    header = package.HEADER.pack(package.MAGIC, 3, 64, 4, 64, 320 + len(data), frames, bytes(24))
    for name in (("ready1",) if direct else ("ready1", "ready2", "Live_A.rx3stem")):
        (directory / name).write_bytes(header + entries + data)


HOST = r'''
#define RX3_PLATFORM_H
#define RX3_OC_LIVE
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <pthread.h>
#include <unistd.h>
#ifdef _WIN32
#define MAP_FAILED ((void *)-1)
#define mmap(a,n,b,c,d,e) calloc(1,n)
#define munmap(p,n) free(p)
#define mprotect(p,n,flags) 0
#define gettimeofday(a,b) (-1)
#define setenv(k,v,x) _putenv_s(k,v)
#define unsetenv(k) _putenv_s(k,"")
#else
#include <sys/mman.h>
#include <sys/time.h>
#endif
'''

CHECK = r'''
static int mock_open(const char *path,int flags,...) {
    if (!strncmp(path,"/media/usb2/",12) && !strstr(path,".rx3")) path="track.mp3";
    return open(path,flags,0600);
}
#define open mock_open
#include "stems/rx3_stems_module.c"
static void load(unsigned deck, const char *path) {
    rx3_stems_module.track_will_load(deck, (void *)1, path);
    rx3_stems_module.track_did_load(deck, (void *)1, path);
}
static void done(const char *file, const char *ticket) {
    FILE *f = fopen(file, "wb");
    assert(f && fputs(ticket, f) >= 0 && !fclose(f));
}
static int matches(const char *name, const char *ticket) {
    char data[65] = {0};
    FILE *f = fopen(name, "rb");
    if (!f) return 0;
    size_t n = fread(data, 1, sizeof(data), f);
    fclose(f);
    return n == strlen(ticket) && !memcmp(data, ticket, n);
}
int main(void) {
#ifdef _WIN32
    _set_fmode(_O_BINARY);
#endif
    char dir[1000], a[1040], b[1040];
    assert(getcwd(dir, sizeof(dir)));
    const char *root = dir;
#ifdef _WIN32
    for (char *p = dir; *p; p++) if (*p == '\\') *p = '/';
    root += 2;
#endif
    snprintf(a, sizeof(a), "%s/OC LINK/Live_A.wav", root);
    snprintf(b, sizeof(b), "%s/OC LINK/Live_B.wav", root);
    assert(stems_live_label(a) && stems_live_label(b));
    assert(!stems_live_label("/OC LINK/x y.wav") && !stems_live_label("/OC LINK/a/b.wav"));
    assert(!stems_live_label("/usb/a.wav") && !stems_live_label("/OC LINK/a.mp3"));
    assert(!stems_live_label("/OC LINK/../a.wav") && !stems_live_label(0));
    assert(stems_live_music("/media/usb1/sda1/Contents/Artist/Title.FLAC"));
    assert(stems_live_music("/media/usb2/sdb1/Album/a (mix).Mp3"));
    assert(!stems_live_music("/media/usb2/sdb1/../private.mp3"));
    assert(!stems_live_music("/media/usb1/sda1/private.txt"));
    assert(!stems_live_music("/tmp/notmusic.wav"));
    setenv("RX3_STEMS_DIR", root, 1);
    setenv("RX3_OC_SESSION", root, 1);
    assert(rx3_stems_module.start(&services) && stems_live_started);
#ifdef DIRECT_FIXTURE
    const char *song="/media/usb2/sdb1/Music/test - (mix) $x.MP3";
    load(0, song);
    for (int i=0;i<300 && !matches("request1","00000002 @file");i++) usleep(10000);
    assert(matches("request1","00000002 @file") && matches("path1",song));
    done("done1","00000002 @file");
    for (int i=0;i<300 && !mix(0).ready;i++) usleep(10000);
    assert(mix(0).ready && stems_decks[0].payloads[0].frames==4410);
    assert(stems_decks[0].payloads[1].pcm_gain==2.0f);
    rx3_stems_module.stop();
    return 0;
#endif
    load(0, a);
    load(1, b);
    for (int i = 0; i < 300 && !matches("request2", "00000002 Live_B"); i++) usleep(10000);
    assert(matches("request1", "00000002 Live_A") && matches("request2", "00000002 Live_B"));
    assert(mix(0).available == 7 && !mix(0).ready && !mix(1).ready);
    struct rx3_pad_event press = {0x411b, 0, 1, 0, 2};
    assert(!pad(&press));
    /* A delayed response may not attach even if both reader and filename recur. */
    load(0, a);
    done("done1", "00000002 Live_A");
    done("done2", "00000002 Live_B"); /* A package with valid CRCs, wrong WAV. */
    for (int i = 0; i < 300 && !matches("request1", "00000004 Live_A"); i++) usleep(10000);
    assert(matches("request1", "00000004 Live_A"));
    usleep(250000);
    assert(!mix(0).ready && !mix(1).ready && !mix(1).available);
    fail_at = calls + 1; /* Simulate a full queue on the first attempt. */
    done("done1", "00000004 Live_A");
    for (int i = 0; i < 300 && !mix(0).ready; i++) usleep(10000);
    assert(mix(0).ready && pad(&press) && !mix(1).ready);
    load(0, b);
    done("done1", "!00000006 Live_B");
    for (int i = 0; i < 300 && mix(0).available; i++) usleep(10000);
    assert(!mix(0).ready && !mix(0).available && !pad(&press));
    load(0, a);
    for (int i = 0; i < 300 && !matches("request1", "00000008 Live_A"); i++) usleep(10000);
    assert(matches("request1", "00000008 Live_A"));
    load(0, "/USB/Contents/Live_A.wav"); /* Normal basename lookup remains intact. */
    for (int i = 0; i < 300 && !matches("request1", ""); i++) usleep(10000);
    assert(matches("request1", "") && mix(0).ready);
    rx3_stems_module.stop();
    assert(!stems_live_started && loader_releases == 1);
    return 0;
}
'''


class LiveStemsTests(unittest.TestCase):
    def test_ordinary_file_on_second_usb(self):
        self.run_probe(True)

    def test_two_decks_late_result_and_fallback(self):
        self.run_probe(False)

    def run_probe(self, direct):
        compiler = shutil.which("gcc") or shutil.which("clang")
        if not compiler:
            self.skipTest("C compiler required")
        with tempfile.TemporaryDirectory(dir=MODULES.parents[1]) as tmp:
            root = Path(tmp).resolve()
            fixture(root, direct)
            source = root / "probe.c"
            source.write_text(("#define DIRECT_FIXTURE\n" if direct else "") + HOST + MOCKS + CHECK)
            exe = root / ("probe.exe" if sys.platform == "win32" else "probe")
            subprocess.run([compiler, "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror",
                            "-Wno-unused-variable", "-Wno-missing-field-initializers", "-I", MODULES,
                            source, "-pthread", "-o", exe], check=True)
            subprocess.run([exe], cwd=root, check=True, timeout=25)
