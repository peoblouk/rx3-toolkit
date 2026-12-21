# SPDX-License-Identifier: MPL-2.0
"""Exercise both player numbers with >60 s banks, using only synthetic audio."""
import hashlib
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import wave

from app.stems import package
from scripts import overcue_link as link
from tests.overcue_phone import Phone, PLAYER


@unittest.skipUnless(sys.platform in ("win32", "linux") and
                     (shutil.which("gcc") or shutil.which("clang")), "host compiler required")
class MusicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.binary = Path(tmp.name) / "music.exe"
        link.build_host(cls.binary, music=True)

    def test_both_decks(self):
        for number, packets in [(1, 5890), (2, 6136)]:
            with self.subTest(player=number), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                audio = bytes([number]) * 3100000
                (root / "source.m4a").write_bytes(audio)
                (root / "source.info").write_bytes(struct.pack(">I", packets) + hashlib.sha256(audio).digest())
                frames = (packets * 1024 + 587) // 588 * 1280
                with Phone(audio, frames) as peer:
                    proc = subprocess.run([self.binary, PLAYER, "auto", "02:00:00:00:00:01", str(number)],
                                          cwd=root, capture_output=True, text=True, timeout=60)
                    self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
                    self.assertTrue(peer.cancelled.wait(1))
                    self.assertEqual(peer.downloaded, audio)
                pages = (frames * 4 + 131071) // 131072
                for role in ("vocal", "drums", "harmonics", "full-mix"):
                    for count in (1, 128, pages):
                        self.assertIn(f"Bank synced {role}.pcm pages={count}/{pages} ", proc.stdout)
                self.assertIn("Bank result=0 remaining=0", proc.stdout)
                result = package.read(root / "stems.part")
                self.assertEqual(result["roles"], ("vocals", "drums"))
                self.assertEqual(result["manifest"]["source_sha256"], link.digest(root / "mix.part").hex())
                self.assertEqual(result["frames"], frames // 320 * 147)
                with wave.open(str(root / "mix.part")) as wav:
                    self.assertEqual(wav.getnframes(), result["frames"])
                    self.assertEqual(wav.getframerate(), 44100)
                    wav.setpos(44000)
                    self.assertEqual(wav.readframes(441), struct.pack("<hh", 3, -3)*441)
