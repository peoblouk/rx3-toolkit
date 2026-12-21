# SPDX-License-Identifier: MPL-2.0
"""Exercise the USB supervisor against isolated fixture directories."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import wave

from scripts import overcue_live as live

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "mod/modules/overcue-live/module.sh"


@unittest.skipUnless(shutil.which("sh"), "POSIX shell required")
class LiveSupervisor(unittest.TestCase):
    def run_script(self, body):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            shutil.copyfile(ROOT / "mod/lib/module-api.sh", root / "api.sh")
            script = MODULE.read_text().replace("/sys/class/net/eth0/address", '"$USB/mac"')
            script = script.replace("/media/usb2/*", '"$USB"/usb2/*')
            script = script.replace("/proc/mounts", '"$USB"/mounts')
            script = script.replace("/dev/shm/oclive.", '"$USB"/shm/oclive.')
            script = script.replace("/mnt/iso/modules/overcue-live/", '"$USB"/iso/')
            (root / "module.sh").write_bytes(script.encode())
            result = subprocess.run(["sh", "-ec", r"""
                . ./api.sh
                . ./module.sh
                USB=$(pwd)
                OUT="$USB/RX3_RUNTIME"
                say() { :; }
                rbp_environment_value() { :; }
                NEW=$$
                oc_box="$USB/box"
                oc_root="$USB/runtime"
                mkdir -p "$oc_box" "$oc_root/cache" "$USB/OC LINK"
                echo 02:00:00:00:00:01 > mac
                ifconfig() { echo '   inet addr:169.254.5.7 Mask:255.255.0.0'; }
            """ + body], cwd=root, capture_output=True, timeout=30, text=True)
            log = root / "runtime/session.log"
            self.assertEqual(result.returncode, 0,
                             result.stderr + result.stdout + (log.read_text() if log.exists() else ""))

    def test_prepare_and_launch_on_large_ram_mount(self):
        self.run_script(r"""
            mkdir shm iso
            echo 'rwfs /tmp tmpfs rw,relatime,size=512k 0 0' > mounts
            echo 'shm /dev/shm tmpfs rw,relatime 0 0' >> mounts
            STEMS_READY=1
            run_hooks "$PREPARE_HOOKS"
            [ -d "$RX3_OC_SESSION" ] && [ "$RX3_OC_SESSION" = "$oc_box" ] || exit 1
            case "$oc_box" in "$USB"/shm/oclive.*) ;; *) exit 1;; esac
            echo worker > iso/oc-player
            dd if=/dev/zero of=iso/ffmpeg bs=1024 count=2112 2>/dev/null
            run_hooks "$POST_LAUNCH_HOOKS"
            supervisor=$!
            cmp iso/ffmpeg "$oc_box/ffmpeg"
            mv "$oc_root/cache" "$oc_root/stopped"
            wait "$supervisor"
            grep 'listening for LOAD' "$oc_root/session.log"
            [ ! -f "$oc_box/ffmpeg" ] && [ ! -f "$oc_box/player" ]
        """)

    def test_setup_errors_are_visible_and_do_not_abort_prepare(self):
        self.run_script(r"""
            mkdir shm iso
            STEMS_READY=0
            oc_live_prepare
            grep 'STEMS not active' "$oc_root/session.log"
            STEMS_READY=1
            echo 'shm /dev/shm tmpfs rw,noexec,relatime 0 0' > mounts
            oc_live_prepare
            [ -z "$oc_box" ]
            grep 'no executable' "$oc_root/session.log"
            echo 'shm /dev/shm tmpfs rw,relatime 0 0' > mounts
            oc_live_prepare
            echo worker > iso/oc-player
            if oc_live_launch; then exit 1; fi
            grep 'Failed to stage' "$oc_root/session.log"
            grep 'no executable' "$oc_root/session-previous.log"
            [ ! -f "$oc_box/player" ]
        """)

    def test_live_queue_cache_and_errors(self):
        self.run_script(r"""
            cat > box/player <<'EOF'
#!/bin/sh
[ "$1" = 169.254.5.7 ] && [ "$2" = auto ] && [ -f "$OC_ANCHOR" ] || exit 1
echo "$4" >> ../calls
[ "$OC_TICKET" != "00000006 Live_A" ] || exit 1
cp source.m4a stems.part
EOF
            chmod 700 box/player
            printf '%064d' 1 > runtime/Live_A.sha
            cp runtime/Live_A.sha box/identity1
            cp runtime/Live_A.sha box/identity2
            echo aac > runtime/Live_A.aacbin
            echo info > runtime/Live_A.info
            echo wav > 'OC LINK/Live_A.wav'
            oc_live_poll 1
            [ ! -f runtime/calls ]
            printf '00000002 Live_A' > box/request1
            oc_live_poll 1
            [ "$(cat box/done1)" = "00000002 Live_A" ]
            [ "$(cat box/ready1)" = aac ]
            oc_live_poll 1
            printf '00000002 Live_A' > box/request2
            oc_live_poll 2
            [ "$(cat box/done2)" = "00000002 Live_A" ]
            [ "$(cat runtime/calls)" = 1 ]
            grep 'Cache hit' runtime/session.log
            printf '00000004 ../Live_A' > box/request1
            oc_live_poll 1
            [ "$(cat box/done1)" = "00000002 Live_A" ]
            printf '%064d' 2 > runtime/Live_A.sha
            printf '00000004 Live_A' > box/request1
            oc_live_poll 1
            [ "$(cat box/done1)" = "!00000004 Live_A" ]
            [ "$(cat runtime/calls)" = 1 ]
            cp runtime/Live_A.sha box/identity1
            printf '00000006 Live_A' > box/request1
            oc_live_poll 1
            [ "$(cat box/done1)" = "!00000006 Live_A" ]
            [ "$(wc -l < runtime/cache/recent)" -eq 1 ]
            [ ! -d "$(echo runtime/job.*)" ]
        """)

    def test_usb_source_is_data_and_cache_is_reusable(self):
        self.run_script(r"""
            mkdir usb2
            track="$USB/usb2/01. DJ mix & title (é).MP3"
            printf 'original' > "$track"
            printf '%s' "$track" > box/path2
            printf '%064d' 3 > box/identity2
            printf '00000002 @file' > box/request2
            cat > box/player <<'EOF'
#!/bin/sh
[ "$4" = 2 ] && [ "$OC_DIRECT" = 1 ] && [ "$(cat "$OC_ORIGINAL")" = original ] || exit 1
[ ! -f source.m4a ] && [ ! -f source.info ] && [ -f anchor.sha ] || exit 1
echo ref > reference.pcm
echo stems > stems.part
EOF
            chmod 700 box/player
            oc_live_poll 2
            [ "$(cat box/done2)" = "00000002 @file" ]
            [ "$(cat box/ready2)" = stems ]
            [ "$(cat "$track")" = original ]
            [ ! -d "$(echo runtime/job.*)" ]
            cp box/path2 box/path1
            cp box/identity2 box/identity1
            RX3_AUDIO_DIR="$USB/pc"
            mkdir "$RX3_AUDIO_DIR"
            touch "$RX3_AUDIO_DIR/active"
            printf '00000008 @file' > box/request1
            oc_live_poll 1
            [ "$(cat box/done1)" = "00000008 @file" ]
            grep 'Cache hit' runtime/session.log
            printf '%064d' 4 > box/identity1
            printf '00000009 @file' > box/request1
            oc_live_poll 1
            [ "$(cat box/done1)" = "!00000009 @file" ]
            grep 'PC master stream active' runtime/session.log
            rm "$RX3_AUDIO_DIR/active"
            printf '%s' "$USB/usb2/../mac" > box/path1
            printf '0000000a @file' > box/request1
            oc_live_poll 1
            [ "$(cat box/done1)" = "!0000000a @file" ]
        """)

    def test_16_most_recent_only(self):
        self.run_script(r"""
            mkdir RX3_STEMS
            echo safe > 'RX3_STEMS/OC LIVE A.rx3stem'
            echo safe > runtime/cache/unknown.pkg
            echo safe > runtime/cache/oc-unknown.pkg
            i=1
            while [ "$i" -le 16 ]; do
                oc_hash=$(printf '%064d' "$i")
                echo "$i" > "runtime/cache/oc-$oc_hash.pkg"
                oc_live_touch
                i=$((i+1))
            done
            oc_hash=$(printf '%064d' 1)
            oc_live_touch
            oc_hash=$(printf '%064d' 17)
            echo 17 > "runtime/cache/oc-$oc_hash.pkg"
            oc_live_touch
            [ "$(wc -l < runtime/cache/recent)" -eq 16 ]
            [ "$(head -1 runtime/cache/recent)" = "$oc_hash" ]
            [ -f "runtime/cache/oc-$(printf '%064d' 1).pkg" ]
            [ ! -e "runtime/cache/oc-$(printf '%064d' 2).pkg" ]
            [ -f runtime/cache/unknown.pkg ] && [ -f runtime/cache/oc-unknown.pkg ]
            [ "$(cat 'RX3_STEMS/OC LIVE A.rx3stem')" = safe ]
        """)


class LiveInput(unittest.TestCase):
    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_track(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            source = root / "test.wav"
            with wave.open(str(source), "wb") as w:
                w.setparams((2, 2, 44100, 0, "NONE", "none"))
                w.writeframes(b"\x00\x20\x00\x10" * 44100)
            output = root / "stage"
            wav = live.prepare_track(source, output, "Test")
            data = output / "RX3_RUNTIME/oc-live"
            self.assertEqual((data / "Test.sha").read_bytes(), live.link.digest(wav).hex().encode())
            self.assertEqual((data / "Test.info").read_bytes()[4:], live.link.digest(data / "Test.aacbin"))
            self.assertFalse(list((data / "cache").iterdir()))
            with self.assertRaises(ValueError):
                live.stage(output, "../invalid", source, b"")
