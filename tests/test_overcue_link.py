# SPDX-License-Identifier: MPL-2.0
"""Real C player against a local, deterministic OverCue direct-source peer."""
import hashlib
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import wave

from scripts import overcue_link as link
from tests.overcue_phone import Phone, PLAYER, PHONE, MAGIC


class ProbeHintTests(unittest.TestCase):
    def test_only_queued_without_tcp_connection(self):
        queued = "  4.093s  STATUS state=2 pages=0/15\n"
        connected = "  4.377s  Provider connected to TCP 50003\n"
        empty = "  8.199s  Source bytes sent including repeat reads: 0\n"
        self.assertIn("50003", link.probe_hint(queued + empty))
        self.assertFalse(link.probe_hint(empty))
        self.assertFalse(link.probe_hint(queued + connected + empty))
        self.assertFalse(link.probe_hint(queued + empty.replace(": 0", ": 122010")))


class WrongBank(Phone):
    def _publish(self):
        super()._publish()
        path = next(p for p in self._files if p.endswith("index.json"))
        self._files[path] = self._files[path].replace(self._token.hex().encode(), b"0" * 64)


class BadMagic(Phone):
    def _publish(self):
        super()._publish()
        path = next(p for p in self._files if p.endswith("drums.s16le.pgz"))
        self._files[path] = b"OVPGZ003" + self._files[path][8:]


class DiscoveryPhone(Phone):
    """Keep UDP 50000 occupied and challenge discovery before the real queue."""
    def _announce(self):
        if not self._sequence:
            control = self._ports["control"]
            queue = MAGIC + b"\xf1\x05\x00\x07SW" + bytes(4) + b"OVRC"
            control.sendto(queue + bytes([169, 254, 1, 23]), (PLAYER, 50102))
            control.sendto(queue + bytes([127, 0, 0, 1, 0]), (PLAYER, 50102))
            self._sequence = 1
            return
        super()._announce()

    def _command(self, data):
        if data[11] == 1:
            assert self._sequence >= 2, "announced a profile before a valid queue"
        super()._command(data)


@unittest.skipUnless(sys.platform in ("win32", "linux"), "Windows or Linux probe")
class OverCueLinkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not (shutil.which("gcc") or shutil.which("clang")):
            raise unittest.SkipTest("requires a C compiler and zlib")
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.binary = Path(tmp.name) / "player.exe"
        link.build_host(cls.binary)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = bytes(range(256)) * 549
        self.frames = link.geometry(38)
        (self.root / "source.m4a").write_bytes(self.source)
        (self.root / "source.info").write_bytes(struct.pack(">I", 38) + hashlib.sha256(self.source).digest())
        self.capture = self.root / "capture"

    def run_player(self, phone=PHONE, player="1"):
        return subprocess.run([self.binary, PLAYER, phone, "02:00:00:00:00:01", player],
                              cwd=self.root, timeout=9, capture_output=True, text=True)

    def check_peer(self, peer, success):
        with peer:
            p = self.run_player()
            self.assertTrue(peer.cancelled.wait(1), (p.stdout, p.stderr, peer.error))
            self.assertEqual(p.returncode, 0 if success else 1, (p.stdout, p.stderr))
            self.assertEqual(peer.downloaded, self.source)
        self.assertEqual(self.capture.exists(), success)
        return p

    def test_complete_source_and_four_roles(self):
        phone = Phone(self.source, self.frames)
        self.check_peer(phone, True)
        self.assertTrue(phone.polled.is_set())
        self.assertEqual(phone.missing_reads, 1)
        self.assertFalse((self.root / "capture.part").exists())
        for role, level in (("vocal", 1), ("drums", 2), ("harmonics", 3), ("full-mix", 6)):
            expected = struct.pack("<hh", level, -level) * self.frames
            self.assertEqual((self.capture / f"{role}.pcm").read_bytes(), expected)
        repeat = self.run_player()
        self.assertEqual(repeat.returncode, 2)
        self.assertIn("capture already exists", repeat.stderr)

    def test_auto_provider_with_occupied_discovery_port(self):
        with DiscoveryPhone(self.source, self.frames) as phone:
            result = self.run_player("auto")
            self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
            self.assertIn("Discovered OverCue provider 127.0.0.1", result.stdout)
            self.assertEqual(phone.downloaded, self.source)
            self.assertTrue(phone.cancelled.wait(1))
        self.assertTrue(self.capture.is_dir())

    def test_corrupt_page_is_not_published(self):
        result = self.check_peer(Phone(self.source, self.frames, corrupt=True), False)
        self.assertIn("Bank decode or integrity error vocal.pcm page=1", result.stderr)
        self.assertIn("Bank result=-2", result.stdout)

    def test_existing_pcm_is_reported_as_storage_failure(self):
        occupied = self.root / "capture.part/drums.pcm"

        class Occupied(Phone):
            def _publish(self):
                super()._publish()
                occupied.write_bytes(b"existing")

        result = self.check_peer(Occupied(self.source, self.frames), False)
        self.assertIn("Bank storage error drums.pcm stage=create", result.stderr)
        self.assertEqual(occupied.read_bytes(), b"existing")

    def test_different_generation_rejected(self):
        result = self.check_peer(WrongBank(self.source, self.frames), False)
        self.assertIn("Bank invalid index", result.stderr)

    def test_wrong_role_format_rejected(self):
        result = self.check_peer(BadMagic(self.source, self.frames), False)
        self.assertIn("Bank invalid table drums.pcm", result.stderr)

    def test_fail_closed_before_network(self):
        self.assertEqual(self.run_player("192.168.10.1").returncode, 2)
        self.assertEqual(self.run_player(player="7").returncode, 2)
        (self.root / "source.m4a").write_bytes(b"changed")
        result = self.run_player(player="2")
        self.assertEqual(result.returncode, 2)
        self.assertIn("Player 2 preflight failed: AAC digest mismatch", result.stderr)
        self.assertFalse((self.root / "capture.part").exists())

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires ffmpeg")
    def test_existing_package_parser_and_coded_timeline(self):
        from app.stems import package
        self.check_peer(Phone(self.source, self.frames), True)
        pair = self.root / "pair"
        link.export_capture(self.root, pair)
        result = package.read(pair / "OC-test.rx3stem")
        self.assertEqual(result["roles"], ("vocals", "drums"))
        self.assertEqual(result["manifest"]["source_sha256"], link.digest(pair / "OC-test.wav").hex())
        with wave.open(str(pair / "OC-test.wav")) as audio:
            self.assertEqual(audio.getnframes(), self.frames * 147 // 320)
            self.assertEqual(audio.getnframes(), result["frames"])
            self.assertEqual((audio.getframerate(), audio.getnchannels()), (44100, 2))

    def test_geometry_limits(self):
        self.assertEqual(link.geometry(217), 483840)
        for invalid in (-1, 0, 2584, 65537):
            with self.assertRaises(ValueError):
                link.geometry(invalid)
