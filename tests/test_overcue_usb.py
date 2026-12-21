# SPDX-License-Identifier: MPL-2.0
"""Check the dedicated USB bench hook without a deck, network, or USB drive."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "native/overcue-link/overcue-test/module.sh"


@unittest.skipUnless(shutil.which("sh"), "POSIX shell required")
class USBTest(unittest.TestCase):
    def shell(self, script, stdin="", cwd=ROOT):
        return subprocess.run(["sh", "-c", script], input=stdin, cwd=cwd,
                              capture_output=True, timeout=10, text=True)

    def test_detect_only_one_link_local_interface(self):
        old = "eth0      Link encap:Ethernet\n   inet addr:169.254.12.3  Bcast:169.254.255.255  Mask:255.255.0.0\n"
        new = "usb0: flags=4163<UP>\n   inet 169.254.5.6 netmask 255.255.0.0 broadcast 169.254.255.255\n"
        for text, expected in [(old, "eth0 169.254.12.3"), (new, "usb0 169.254.5.6"),
                               (old + new, ""), (new.replace("169.254.", "192.168."), ""),
                               (old.replace("255.255.0.0", "255.255.255.0"), "")]:
            result = self.shell(". mod/lib/module-api.sh\n. native/overcue-link/overcue-test/module.sh\noc_test_link", text)
            self.assertEqual(result.stdout.strip(), expected, result.stderr)
            self.assertEqual(result.returncode, 0 if expected else 1)

    def test_one_shot_with_stub_player(self):
        self.run_hook(False)

    def test_delayed_usb_address_and_renumbering(self):
        result = self.shell(r"""
            . mod/lib/module-api.sh
            . native/overcue-link/overcue-test/module.sh
            elapsed=0
            sleep() { elapsed=$((elapsed+$1)); }
            ifconfig() {
                echo 'eth0 Link encap:Ethernet'
                [ "$elapsed" -ge 60 ] || return 0
                echo "   inet addr:$ip Mask:255.255.0.0"
            }
            ip=169.254.22.91
            oc_test_wait_link || exit 1
            [ "$oc_pair" = "eth0 $ip" ] || exit 2
            ip=169.254.5.7
            oc_test_wait_link || exit 3
            [ "$oc_pair" = "eth0 $ip" ] || exit 4
        """)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("eth0", result.stdout)

    def test_timeout_reports_ambiguous_link_without_selecting_one(self):
        result = self.shell(r"""
            . mod/lib/module-api.sh
            . native/overcue-link/overcue-test/module.sh
            elapsed=0
            sleep() { elapsed=$((elapsed+$1)); }
            ifconfig() {
                echo 'eth0 Link encap:Ethernet HWaddr 02:00:00:00:00:01'
                echo '    inet addr:169.254.22.91 Mask:255.255.0.0'
                echo 'usb0: flags=4163<UP>'
                echo '    inet 169.254.1.2 netmask 255.255.0.0'
            }
            oc_test_wait_link && exit 1
            [ -z "$oc_pair" ] && [ "$elapsed" -eq 150 ]
        """)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("eligible=2", result.stdout)
        self.assertNotIn("02:00:00", result.stdout)

    def test_two_songs_and_no_replay(self):
        self.run_hook(True)

    def test_incomplete_second_song_stays_private(self):
        self.run_hook(True, fail_second=True)

    def test_retry_only_b_preserves_existing_a(self):
        self.run_hook(True, only_b=True)

    def run_hook(self, music, fail_second=False, only_b=False):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            out = root / "RX3_RUNTIME"
            out.mkdir()
            src = root / "iso"
            src.mkdir()
            (src / "phone.txt").write_bytes(b"169.254.1.25\n")
            for name in ("source.info", "source.m4a"):
                (src / name).write_bytes(b"fixture")
            (src / "oc-player").write_bytes(b'#!/bin/sh\necho "stub $*"\n')
            if music:
                (root / "RX3_STEMS").mkdir()
                (root / "OC LIVE").mkdir()
                if only_b:
                    (root / "OC LIVE/OC LIVE A.wav").write_bytes(b"keep wav")
                    (root / "RX3_STEMS/OC LIVE A.rx3stem").write_bytes(b"keep stems")
                (out / "oc-input").mkdir()
                for label in "AB":
                    (src / (label + ".info")).write_bytes(label.encode())
                    (out / "oc-input" / (label + ".aacbin")).write_bytes(label.encode())
                stub = '#!/bin/sh\necho "stub $*"\ncp source.info mix.part\n'
                if fail_second:
                    stub += '[ "$4" != 2 ] || exit 1\n'
                (src / "oc-player").write_bytes((stub + 'cp source.m4a stems.part\n').encode())
            module = MODULE.read_text(encoding="utf-8").replace("/mnt/iso/modules/overcue-test", '"$USB/iso"')
            module = module.replace("/sys/class/net/$oc_if/address", "$USB/mac")
            module = module.replace("/proc/meminfo", "/dev/null").replace("/proc/net/udp", "/dev/null").replace("/proc/net/tcp", "/dev/null")
            (root / "mac").write_bytes(b"02:00:00:00:00:01\n")
            (root / "module.sh").write_bytes(module.encode())
            shutil.copyfile(ROOT / "mod/lib/module-api.sh", root / "api.sh")
            script = """
                USB=$(pwd)
                OUT="$USB/RX3_RUNTIME"
                . ./api.sh
                . ./module.sh
                say() { echo "$*"; }
                sync() { :; }
                sleep() { :; }
                ifconfig() {
                    ip=169.254.2.3
                    if [ -f "$USB/OC LIVE/OC LIVE A.wav" ]; then ip=169.254.22.91; fi
                    printf 'eth0\\n inet addr:%s Mask:255.255.0.0\\n' "$ip"
                }
                run_hooks "$PREPARE_HOOKS" && run_hooks "$POST_LAUNCH_HOOKS"
            """
            def trigger():
                r = self.shell(script, cwd=root)
                self.assertEqual(r.returncode, 0, r.stderr)

            log = out / "overcue-test/session.log"
            trigger()
            self.assertFalse(log.exists())
            marker = out / "overcue.once"
            marker.write_bytes(b"B" if only_b else b"")
            (out / "settings.cfg").write_bytes(b"version = 1\novercue-test.enabled = off\n")
            trigger()
            self.assertTrue(marker.exists())
            self.assertFalse(log.exists())
            (out / "settings.cfg").write_bytes(b"version = 1\n")
            trigger()
            for _ in range(50):
                if log.exists() and "Session exit" in log.read_text():
                    break
                time.sleep(.1)
            text = log.read_text()
            if only_b:
                self.assertNotIn("Starting OC LIVE A", text)
                self.assertFalse((out / "overcue-test/A").exists())
                self.assertEqual(text.count("stub "), 1)
            else:
                self.assertIn("stub 169.254.2.3 169.254.1.25 02:00:00:00:00:01 1", text)
            self.assertIn("Session exit 1" if fail_second else "Session exit 0", text)
            if music:
                self.assertIn("stub 169.254.22.91 169.254.1.25 02:00:00:00:00:01 2", text)
                self.assertEqual("OC LIVE B worker exit 1" in text, fail_second)
                for label in "AB":
                    for folder, ext in (("OC LIVE", ".wav"), ("RX3_STEMS", ".rx3stem")):
                        target = root / folder / ("OC LIVE " + label + ext)
                        if only_b and label == "A":
                            self.assertEqual(target.read_bytes(), b"keep wav" if ext==".wav" else b"keep stems")
                        elif label == "B" and fail_second:
                            self.assertFalse(target.exists())
                        else:
                            self.assertEqual(target.read_bytes(), label.encode())
            self.assertFalse(marker.exists())
            marker.touch()
            trigger()
            self.assertEqual(log.read_text(), text)
            self.assertTrue(marker.exists())
