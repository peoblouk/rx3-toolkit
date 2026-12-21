# SPDX-License-Identifier: MPL-2.0
"""Loopback peer for the direct AAC transport. No model or real phone involved."""
import hashlib
import json
import select
import socket
import struct
import threading
import time
import zlib
from contextlib import ExitStack


# Use a separate control port for the player on the same loopback IP.
PLAYER, PHONE = "127.0.0.1", "127.0.0.1"
MAGIC = b"Qspt1WmJOL"
PAGE = 131072


def _words(*values):
    return struct.pack(f">{len(values)}I", *values)


def _opaque(data):
    return _words(len(data)) + data + bytes(-len(data) % 4)


def _read_opaque(data, at):
    n, = struct.unpack_from(">I", data, at)
    end = at + 4 + n
    assert end <= len(data)
    return data[at + 4:end], end + (-n % 4)


def _recv(s, n):
    result = bytearray()
    while len(result) < n:
        block = s.recv(n - len(result))
        if not block:
            raise EOFError("short OCSR reply")
        result.extend(block)
    return result


def _bank(frames, level, corrupt):
    """Zero-cost synthetic stems apart from compressing one page and its tail."""
    total = frames * 4
    count = (total + PAGE - 1) // PAGE
    table = bytearray(struct.pack(">8sIIQ", b"OVPGZ001", PAGE, count, total))
    payload = bytearray()
    encoded = {}
    for i in range(count):
        size = min(PAGE, total - i * PAGE)
        if size not in encoded:
            pcm = struct.pack("<hh", level, -level) * (size // 4)
            encoded[size] = zlib.compress(pcm), hashlib.sha256(pcm).digest()
        compressed, digest = encoded[size]
        if corrupt and i == 0:
            digest = bytes([digest[0] ^ 1]) + digest[1:]
        payload.extend(bytes(7))  # Live banks permit gaps between payloads.
        offset = 24 + count * 48 + len(payload)
        table.extend(struct.pack(">QII32s", offset, len(compressed), size, digest))
        payload.extend(compressed)
    return bytes(table + payload)


class Phone:
    """One direct-source generation with in-memory NFS files and no host mounts."""
    def __init__(self, source: bytes, frames: int, corrupt=False):
        if not 0 < frames <= 4096 * PAGE // 4:
            raise ValueError("invalid test geometry")
        self.source, self.frames, self.corrupt = source, frames, corrupt
        self.downloaded = b""
        self.cancelled = threading.Event()
        self.polled = threading.Event()
        self.missing_reads = 0
        self.error = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._ports = {}
        self._files = {"": None}
        self._player = self._session = self._token = None
        self._sequence = self._control = 0

    def __enter__(self):
        self._stack = ExitStack()
        try:
            for name, port in (("link", 50000), ("control", 50002), ("mapper", 50111),
                               ("mount", 0), ("nfs", 0)):
                s = self._stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                s.bind((PHONE, port))
                self._ports[name] = s
            self._thread.start()
            return self
        except BaseException:
            self._stack.close()
            raise

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(timeout=3)
        self._stack.close()
        if self._thread.is_alive():
            raise TimeoutError("simulated phone did not stop")
        if self.error is not None and exc[0] is None:
            raise self.error

    def _serve(self):
        due = 0
        try:
            while not self._stop.is_set():
                ready, _, _ = select.select(list(self._ports.values()), [], [], 0.02)
                for s in ready:
                    try:
                        data, peer = s.recvfrom(65535)
                    except ConnectionResetError:  # Windows UDP after player exit
                        continue
                    if peer[0] != PLAYER:
                        continue
                    if s is self._ports["link"]:
                        self._keepalive(data)
                    elif s is self._ports["control"]:
                        self._command(data)
                    else:
                        s.sendto(self._rpc(s, data), peer)
                if self._player and time.monotonic() >= due and not self.cancelled.is_set():
                    self._announce()
                    due = time.monotonic() + 0.25
        except Exception as exc:
            self.error = exc

    def _keepalive(self, data):
        assert len(data) == 54 and data[:12] == MAGIC + b"\x06\x00"
        assert b"XDJ-RX3" in data[12:32] and data[32:36] == b"\x01\x02\x00\x36"
        assert 1 <= data[36] <= 6 and data[37] == 1
        assert data[44:] == socket.inet_aton(PLAYER) + b"\x01\x00\x00\x00\x01\x00"
        assert self._player in (None, data[36])
        self._player = data[36]

    def _announce(self):
        self._sequence += 1
        ip = socket.inet_aton(PHONE)
        seq = _words(self._sequence) + b"OVRC"
        control = self._ports["control"]
        if not self.polled.is_set():
            poll = MAGIC + bytes([0xf1, 8, self._player]) + bytes(7) + b"OVRD"
            control.sendto(poll + ip + bytes(4) + b"12345678", (PLAYER, 50102))
        control.sendto(MAGIC + b"\xf1\x05\x00\x07SW" + seq + ip, (PLAYER, 50102))
        if self._token:
            pages = (self.frames * 4 + PAGE - 1) // PAGE
            status = MAGIC + bytes([0xf1, 8, 4, self._player]) + b"SW" + seq + self._token
            status += struct.pack(">HH4xQI", pages, pages, self.frames, PAGE) + ip + bytes(16)
            control.sendto(status, (PLAYER, 50102))

    def _command(self, data):
        assert self._player and data[:11] == MAGIC + b"\xf1"
        if data[11] == 9:
            assert len(data) == 128 and data[12] == self._player
            assert data[13:32] == bytes(7) + b"OVRD" + bytes(8)
            assert data[32:40] == b"12345678" and data[40:48] == self._session
            assert data[96:100] == bytes([255]) * 4 and data[100:] == bytes(28)
            self.polled.set()
            return
        if data[11] == 10:
            assert data[24:56] == self._token and data[72:] == b"RX3 Toolkit test"
            assert data[68:72] == struct.pack(">HH", len(data) - 72, 0)
            return
        if data[11] == 1:
            assert len(data) == 48 and data[12:16] == bytes([self._player, 0, 0, 1])
            assert data[16:24] == socket.inet_aton(PLAYER) + b"OVPC"
            assert data[24:32] != bytes(8) and self._session in (None, data[24:32])
            assert data[32:] == _words(1, 0, 0, 0)
            self._session = data[24:32]
            return
        assert self._session and len(data) == 112 and data[11] == 7
        assert data[13:16] == bytes([self._player]) + b"SW" and data[20:24] == b"OVRC"
        seq, = struct.unpack_from(">I", data, 16)
        assert seq > self._control
        self._control = seq
        token = data[24:56]
        assert token != bytes(32) and data[56:68] != bytes(12)
        assert data[68:88] == struct.pack(">HHQQ", 50003, 3, len(self.source), self.frames)
        assert data[96:] == struct.pack(">QQ", 3, 0)
        action = data[12]
        if self._token is None:
            assert action == 1
            self._token = token
            self._download()
            self._publish()
        assert self._token == token and action in (1, 2, 3, 4)
        if action == 3:
            self.cancelled.set()
        else:
            self._announce()

    def _download(self):
        source = bytearray()
        with socket.create_connection((PLAYER, 50003), timeout=2, source_address=(PHONE, 0)) as s:
            for token, offset, count, status in (
                    (bytes(32), 0, 1, 1), (self._token, len(self.source), 1, 2),
                    (self._token, 0, 65537, 2), (self._token, 2**64 - 1, 2, 2)):
                s.sendall(b"OCSR0001" + token + struct.pack(">QII", offset, count, 0))
                assert _recv(s, 24) == struct.pack(">8sIIQ", b"OCSR0001", status, 0, offset)
            while len(source) < len(self.source):
                count = min(65536, len(self.source) - len(source))
                request = b"OCSR0001" + self._token + struct.pack(">QII", len(source), count, 0)
                s.sendall(request)
                reply = _recv(s, 24)
                assert reply == struct.pack(">8sIIQ", b"OCSR0001", 0, count, len(source))
                source.extend(_recv(s, count))
        self.downloaded = bytes(source)
        assert self.downloaded == self.source

    def _publish(self):
        bundle = self._token.hex()
        index = dict(schema="overcue-ephemeral/1", bundle=bundle, frames=self.frames,
                     three_part=2, progressive=1, page_bytes=PAGE)
        for folder in ("ephemeral", "stems"):
            for path in ("CDJMODS", f"CDJMODS/{folder}", f"CDJMODS/{folder}/{bundle}"):
                self._files[path] = None
        self._files[f"CDJMODS/ephemeral/{bundle}/index.json"] = json.dumps(index).encode()
        for role, level in (("vocal", 1), ("drums", 2), ("harmonics", 3), ("full-mix", 6)):
            path = f"CDJMODS/stems/{bundle}/stems-sidecar-{role}.s16le.pgz"
            self._files[path] = _bank(self.frames, level, self.corrupt and role == "vocal")

    def _rpc(self, s, data):
        xid, call, rpc, program, version, proc = struct.unpack_from(">6I", data)
        assert (call, rpc) == (0, 2)
        _, pos = _read_opaque(data, 28)  # credentials
        _, pos = _read_opaque(data, pos + 4)  # verifier
        args = data[pos:]
        reply = _words(xid, 1, 0, 0, 0, 0)
        if s is self._ports["mapper"]:
            assert (program, version, proc) == (100000, 2, 3)
            prog, ver, proto, _ = struct.unpack(">4I", args)
            assert proto == socket.IPPROTO_UDP
            name = {(100005, 1): "mount", (100003, 2): "nfs"}[prog, ver]
            return reply + _words(self._ports[name].getsockname()[1])
        if s is self._ports["mount"]:
            assert (program, version, proc) == (100005, 1, 1)
            assert args == _opaque("/C/".encode("utf-16le"))
            return reply + _words(0) + (1).to_bytes(32, "big")
        assert (program, version) == (100003, 2)
        names = list(self._files)
        index = int.from_bytes(args[:32], "big")
        assert 1 <= index <= len(names)
        path = names[index - 1]
        if proc == 4:
            name, _ = _read_opaque(args, 32)
            path = (path + "/" if path else "") + name.decode("utf-16le")
            if path not in self._files:
                return reply + _words(2)
            index = names.index(path) + 1
        content = self._files[path]
        kind = 2 if content is None else 1
        attrs = _words(kind, 0o40555 if kind == 2 else 0o100444, 1, 0, 0,
                       len(content or b""), 8192, 0, 1, 1, index, 0, 0, 1, 0, 1, 0)
        if proc == 4:
            return reply + _words(0) + index.to_bytes(32, "big") + attrs
        if proc == 1:
            return reply + _words(0) + attrs
        assert proc == 6 and content is not None
        offset, count, _ = struct.unpack_from(">III", args, 32)
        assert 0 < count <= 8192
        if (path.endswith("-vocal.s16le.pgz") and not self.missing_reads
                and offset < 72 and offset + count >= 72):
            content = content[:24] + bytes(48) + content[72:]
            self.missing_reads += 1
        return reply + _words(0) + attrs + _opaque(content[offset:offset + count])
