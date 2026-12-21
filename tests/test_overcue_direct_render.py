# SPDX-License-Identifier: MPL-2.0
"""Verify ordinary-track timing, gain and identity independently of network I/O."""
import hashlib
import math
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

from app.stems import package, stem
from scripts import overcue_link as link


def signal(i):
    # High-frequency content makes even a half-sample error visible.
    return round(12500 * math.sin(i * 1.13) + 5800 * math.cos(i * 0.13))


def stereo(value):
    return struct.pack("<hh", value, -value)


@unittest.skipUnless(sys.platform in ("win32", "linux") and
                     (shutil.which("gcc") or shutil.which("clang")), "host compiler required")
class DirectRender(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        cls.exe = Path(work.name) / "render.exe"
        driver = b"""#include <stdlib.h>
int oc_render_pair(unsigned);
int main(int argc, char **argv) {
    return argc == 2 && !oc_render_pair((unsigned)atoi(argv[1])) ? 0 : 1;
}
"""
        compiler = shutil.which("gcc") or shutil.which("clang")
        libs = ["-static"] if sys.platform == "win32" else []
        subprocess.run([compiler, *link.FLAGS, *link.music_flags(False, True),
                        "-x", "c", "-", *libs, "-lz", "-lm", "-o", cls.exe],
                       input=driver, check=True)

    def prepare(self, count, drift=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        capture = self.root / "capture"
        capture.mkdir()
        self.digest = hashlib.sha256(b"original compressed file").hexdigest()
        (self.root / "anchor.sha").write_bytes(self.digest.encode())
        packets = 1 + (count + 1023) // 1024
        self.frames = (packets * 1024 + 587) // 588 * 1280

        def sample(t, returned):
            # A quiet, shifted tail must fail even with a loud matching intro.
            if drift and t >= 47040:
                return signal(t + int(returned)) // 20
            return signal(t)

        (self.root / "reference.pcm").write_bytes(
            b"".join(stereo(sample(i, False)) for i in range(count)))
        pcm = b"".join(stereo(sample(i * 147 / 320 - 1053.5, True)) for i in range(self.frames))
        for role in ("full-mix", "vocal", "drums"):
            (capture / (role + ".pcm")).write_bytes(pcm)

    def render(self, success):
        result = subprocess.run([self.exe, str(self.frames)], cwd=self.root,
                                env=dict(os.environ, OC_DIRECT="1"), text=True,
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0 if success else 1, (result.stdout, result.stderr))
        dest = self.root / "stems.part"
        self.assertEqual(dest.exists(), success)
        return package.read(dest) if success else result.stderr

    def test_alignment_and_padding(self):
        # 147 packets make exactly 256 blocks of 588 samples. The last 30
        # output samples then lie beyond the returned 96 kHz mix.
        for n in (14857, 146 * 1024):
            with self.subTest(samples=n):
                self.prepare(n)
                result = self.render(True)
                self.assertEqual(result["manifest"]["source_sha256"], self.digest)
                self.assertEqual(result["frames"], n)
                for member in result["members"][:2]:
                    with member.open() as f:
                        header = stem.HEADER.unpack(f.read(64))
                        self.assertEqual(header[3], 3)
                        self.assertEqual(header[5], n)
                        self.assertEqual(struct.unpack_from("<f", header[6])[0], 2.0)
                        pcm = f.read()
                    self.assertEqual(len(pcm), n * 4)
                    for i in (0, 4703, 4704, 9408, n - 64):
                        left, right = struct.unpack_from("<hh", pcm, i * 4)
                        self.assertAlmostEqual(left * 2, signal(i), delta=16)
                        self.assertAlmostEqual(right * 2, -signal(i), delta=16)

    def test_local_drift_rejected(self):
        self.prepare(95000, drift=True)
        self.assertIn("alignment failed", self.render(False))

    def test_wrong_duration_rejected(self):
        self.prepare(14857)
        self.frames += 1280
        self.assertIn("durations disagree", self.render(False))

    def test_invalid_identity_rejected(self):
        self.prepare(14857)
        (self.root / "anchor.sha").write_bytes(b"x" * 64)
        self.assertIn("SHA-256 mismatch", self.render(False))
