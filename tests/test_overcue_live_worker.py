# SPDX-License-Identifier: MPL-2.0
"""Live direct AAC worker against the loopback phone and a loaded WAV."""
import hashlib
import os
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


class LivePhone(Phone):
    def _command(self, data):
        if data[11] == 10:
            assert data[24:56] == self._token and data[72:] == b"RX3 Live"
            assert data[68:72] == struct.pack(">HH", len(data) - 72, 0)
            return
        super()._command(data)

    def _publish(self):
        super()._publish()
        # The live renderer derives INST from the deck mix, vocals and drums.
        del self._files[next(p for p in self._files if p.endswith("harmonics.s16le.pgz"))]


@unittest.skipUnless(sys.platform in ("win32", "linux") and
                     (shutil.which("gcc") or shutil.which("clang")), "host compiler required")
class LiveWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.binary = Path(tmp.name) / "live.exe"
        link.build_host(cls.binary, live=True)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.audio = bytes(range(256)) * 512
        self.frames = link.geometry(38)
        (self.root / "source.m4a").write_bytes(self.audio)
        (self.root / "source.info").write_bytes(struct.pack(">I", 38) + hashlib.sha256(self.audio).digest())
        self.ticket = "01234567 TestTrack"
        self.request = self.root / "request"
        self.request.write_bytes(self.ticket.encode())
        self.anchor = self.root / "test reference.wav"
        self.write_anchor()

    def write_anchor(self, level=3, rate=44100):
        with wave.open(str(self.anchor), "wb") as w:
            w.setparams((2, 2, rate, 0, "NONE", ""))
            w.writeframes(struct.pack("<hh", level, -level) * (self.frames // 320 * 147))
        (self.root / "anchor.sha").write_bytes(link.digest(self.anchor).hex().encode())

    def play(self, peer=LivePhone, success=False):
        env = dict(os.environ, OC_REQUEST=str(self.request), OC_TICKET=self.ticket,
                   OC_ANCHOR=str(self.anchor))
        with peer(self.audio, self.frames) as phone:
            proc = subprocess.run([self.binary, PLAYER, "auto", "02:00:00:00:00:01", "2"],
                                  cwd=self.root, env=env, capture_output=True, text=True, timeout=9)
            self.assertEqual(proc.returncode, 0 if success else 1, (proc.stdout, proc.stderr))
            self.assertTrue(phone.cancelled.wait(1), (proc.stdout, proc.stderr))
        self.assertEqual((self.root / "stems.part").exists(), success)
        self.assertFalse((self.root / "mix.part").exists())
        return proc

    def test_publishes_only_verified_package(self):
        proc = self.play(success=True)
        self.assertIn("Live full-mix and WAV identity verified", proc.stdout)
        pkg = package.read(self.root / "stems.part")
        self.assertEqual(pkg["roles"], ("vocals", "drums"))
        self.assertEqual(pkg["manifest"]["source_sha256"], link.digest(self.anchor).hex())
        self.assertFalse((self.root / "capture/harmonics.pcm").exists())

    def test_same_size_wrong_audio(self):
        self.write_anchor(level=-3)
        self.assertIn("alignment failed", self.play().stderr)

    def test_bad_wav_format(self):
        self.write_anchor(rate=48000)
        self.assertIn("header mismatch", self.play().stderr)

    def test_bad_digest(self):
        (self.root / "anchor.sha").write_bytes(b"0" * 64)
        self.assertIn("SHA-256 mismatch", self.play().stderr)

    def test_new_load_after_source_fetch(self):
        request = self.request

        class Superseded(LivePhone):
            def _publish(self):
                super()._publish()
                request.write_bytes(b"new LOAD")

        self.assertIn("cancelled or superseded", self.play(Superseded).stderr)
