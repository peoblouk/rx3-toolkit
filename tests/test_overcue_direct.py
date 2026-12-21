# SPDX-License-Identifier: MPL-2.0
"""Ordinary LOAD input to resident package using a loopback provider, no phone."""
import hashlib
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

from app.stems import package, stem
from scripts import overcue_link as link
from tests.overcue_phone import PAGE, PLAYER
from tests.test_overcue_live_worker import LivePhone


def pack_pcm(pcm):
    count = (len(pcm) + PAGE - 1) // PAGE
    table = bytearray(struct.pack(">8sIIQ", b"OVPGZ001", PAGE, count, len(pcm)))
    payload = bytearray()
    for pos in range(0, len(pcm), PAGE):
        part = pcm[pos:pos + PAGE]
        compressed = zlib.compress(part)
        table.extend(struct.pack(">QII32s", 24 + count * 48 + len(payload),
                                 len(compressed), len(part), hashlib.sha256(part).digest()))
        payload.extend(compressed)
    return bytes(table + payload)


class DirectPhone(LivePhone):
    def __init__(self, root):
        super().__init__(b"", 1)
        self.root = root

    def _command(self, data):
        if data[11] == 7 and self._token is None:
            self.source = (self.root / "source.m4a").read_bytes()
            info = (self.root / "source.info").read_bytes()
            assert info[4:] == hashlib.sha256(self.source).digest()
            self.frames = link.geometry(int.from_bytes(info[:4], "big"))
        super()._command(data)

    def _publish(self):
        super()._publish()
        # Emulate only the provider's coded timeline. The role files remain
        # synthetic, so no client-side audio separation is needed in this test.
        pcm = subprocess.check_output([
            "ffmpeg", "-nostdin", "-v", "error", "-ignore_editlist", "1",
            "-i", self.root / "source.m4a", "-af",
            f"aresample=88200,adelay=59S:all=1,aresample=96000,apad,atrim=end_sample={self.frames}",
            "-f", "s16le", "-"], timeout=8)
        assert len(pcm) == self.frames * 4
        key = next(k for k in self._files if k.endswith("full-mix.s16le.pgz"))
        self._files[key] = pack_pcm(pcm)


@unittest.skipUnless(sys.platform == "win32" and shutil.which("ffmpeg") and
                     (shutil.which("gcc") or shutil.which("clang")),
                     "Windows host test: Linux requires a physical USB mount")
class DirectTrack(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.binary = Path(tmp.name) / "player.exe"
        link.build_host(cls.binary, live=True)

    def test_original_to_package(self):
        for ext in ("mp3", "wav", "flac", "aiff", "m4a", "aac"):
            with self.subTest(ext=ext), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                source = root / ("DJ set & mix." + ext)
                subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i",
                                "sine=frequency=723:sample_rate=48000:duration=1.27",
                                "-ac", "2", source], check=True, timeout=8)
                digest = link.digest(source).hex()
                (root / "anchor.sha").write_bytes(digest.encode())
                env = dict(os.environ, OC_DIRECT="1", OC_ORIGINAL=str(source),
                           OC_CODEC=shutil.which("ffmpeg"))
                with DirectPhone(root) as phone:
                    run = subprocess.run([self.binary, PLAYER, "auto", "02:00:00:00:00:01", "1"],
                                         env=env, cwd=root, capture_output=True, timeout=12)
                    self.assertEqual(run.returncode, 0, (run.stdout, run.stderr))
                    self.assertEqual(phone.downloaded, (root / "source.m4a").read_bytes())
                raw = subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error",
                                               "-flags2", "+skip_manual", "-i", source,
                                               "-ar", "44100", "-ac", "2", "-f", "s16le", "-"])
                result = package.read(root / "stems.part")
                self.assertEqual(result["manifest"]["source_sha256"], digest)
                self.assertEqual(link.digest(source).hex(), digest)
                self.assertEqual(result["frames"], len(raw) // 4)
                self.assertEqual(result["roles"], ("vocals", "drums"))
                for member in result["members"][:2]:
                    with member.open() as f:
                        header = stem.HEADER.unpack(f.read(64))
                        self.assertEqual(header[3], 3)
                        self.assertEqual(struct.unpack_from("<f", header[6])[0], 2.0)
