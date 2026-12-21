# SPDX-License-Identifier: MPL-2.0
"""Build a standalone OverCue probe, stage a short AAC clip or export a test pair.
Run from the checkout root with python -m scripts.overcue_link.
"""
import argparse
import hashlib
import ipaddress
import json
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import wave

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build/overcue-link"
SRC = ROOT / "native/overcue-link"
SOURCES = [str(SRC / f"{name}.c") for name in ("player", "bank", "nfs")]
FLAGS = ["-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-pthread"]
ZLIB_REV = "da607da739fa6047df13e66a2af6b8bec7c2a498"


def music_flags(music, live=False):
    flags = ["-DOC_LIVE"] if live else []
    return [*flags, "-DOC_TWO_TRACK", str(SRC / "render.c")] if music or live else []


def build_host(dest, music=False, live=False):
    compiler = shutil.which("gcc") or shutil.which("clang")
    if not compiler or sys.platform not in ("win32", "linux"):
        raise RuntimeError("use Linux GCC/clang or Windows MinGW-w64 with zlib and pthread")
    libs = ["-static", "-lz", "-lws2_32", "-lbcrypt"] if sys.platform == "win32" else ["-lz"]
    subprocess.run([compiler, *FLAGS, *SOURCES, *music_flags(music, live), *libs, "-lm", "-o", dest], check=True)


def build_arm(zig, zlib, dest, music=False, live=False):
    rev = subprocess.check_output(["git", "-C", zlib, "rev-parse", "HEAD"], text=True).strip()
    if rev != ZLIB_REV:
        raise ValueError(f"expected upstream zlib v1.3.2 at {ZLIB_REV}")
    files = [zlib / f"{name}.c" for name in ("adler32", "crc32", "inffast", "inflate", "inftrees", "zutil")]
    subprocess.run([zig, "cc", "-target", "arm-linux.3.0.101-musleabi", "-mcpu=cortex_a9",
                    "-static", "-s", *(["-mfloat-abi=softfp"] if live else []),
                    *FLAGS, "-I" + str(zlib), *SOURCES, *music_flags(music, live),
                    *files, "-lm", "-o", dest], check=True)
    elf = dest.read_bytes()
    if (elf[:6] != b"\x7fELF\x01\x01" or struct.unpack_from("<HH", elf, 16) != (2, 40)
            or struct.unpack_from("<I", elf, 36)[0] != 0x05000200):
        raise RuntimeError("unexpected ARM binary")
    print("Cortex-A9 SHA-256", hashlib.sha256(elf).hexdigest())


def geometry(packets):
    frames = ((packets * 1024 + 587) // 588) * 1280
    if not 0 < packets <= 2583 or frames > 60 * 96000:
        raise ValueError("use at most 59 seconds of AAC for this bench")
    return frames


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").digest()


def stage(dest, audio=None):
    """Produce a fresh kit. No paths from the PC accompany the AAC file."""
    if dest.exists():
        raise FileExistsError("choose a fresh local kit directory")
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        kit = Path(tmp) / "OCLINK"
        kit.mkdir()
        target = kit / "source.m4a"
        if audio:
            # One explicit bounded test excerpt. Never pair a capture with
            # this input's original timeline (priming, padding, resampling).
            src = ["-i", audio, "-t", "59"]
        else:
            src = ["-f", "lavfi", "-i", "sine=frequency=440:duration=5"]
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *src, "-map", "0:a:0", "-map_metadata",
                        "-1", "-ac", "2", "-ar", "44100", "-c:a", "aac", "-profile:a", "aac_low",
                        "-b:a", "192k", "-movflags", "+faststart", target], check=True)
        data = subprocess.check_output(["ffprobe", "-v", "error", "-ignore_editlist", "1",
                                        "-count_packets", "-show_streams", "-of", "json", target])
        stream, = json.loads(data)["streams"]
        if (stream["codec_name"], stream["profile"], stream["channels"], stream["sample_rate"]) != (
                "aac", "LC", 2, "44100"):
            raise ValueError("expected AAC-LC stereo 44.1 kHz")
        packets = int(stream["nb_read_packets"])
        print("AAC packets", packets, "coded output frames", geometry(packets))
        (kit / "source.info").write_bytes(struct.pack(">I", packets) + digest(target))
        shutil.copyfile(OUT / "oc-player", kit / "oc-player")
        shutil.copyfile(SRC / "bench.sh", kit / "bench.sh")
        shutil.copyfile(OUT / "zlib/LICENSE", kit / "ZLIB-LICENSE.txt")
        kit.rename(dest)


def export_capture(kit, dest):
    """Offline audition pair. Only the captured full mix owns this timeline."""
    from app.stems import package, stem
    if dest.exists():
        raise FileExistsError("refusing to replace existing output")
    bank = kit / "capture"
    frames, = struct.unpack(">I", (bank / "frames.be").read_bytes())
    if not 0 < frames <= 60 * 96000 or frames % 1280:
        raise ValueError("invalid coded frame count")
    for role in ("vocal", "drums", "harmonics", "full-mix"):
        p = bank / f"{role}.pcm"
        if p.is_symlink() or not p.is_file() or p.stat().st_size != frames * 4:
            raise ValueError(f"incomplete {role}")
    count = frames // 320 * 147
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        root = Path(tmp)
        pair = root / "pair"
        pair.mkdir()
        inputs = {}
        wav = pair / "OC-test.wav"
        for role in ("full-mix", "vocal", "drums"):
            # Same filter, duration and origin for all three signals.
            pcm = subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-f", "s16le",
                "-ar", "96000", "-ac", "2", "-i", bank / f"{role}.pcm",
                "-ar", "44100", "-f", "s16le", "-"])
            if len(pcm) != count * 4:
                raise ValueError("resampler changed the expected frame count")
            if role == "full-mix":
                with wave.open(str(wav), "wb") as w:
                    w.setparams((2, 2, 44100, 0, "NONE", ""))
                    w.writeframes(pcm)
            else:
                target = root / role
                target.write_bytes(stem.HEADER.pack(stem.MAGIC, 44100, 2, 2, 64, count, bytes(32)) + pcm)
                inputs["vocals" if role == "vocal" else role] = target
        package.write(pair / "OC-test.rx3stem", inputs, None,
                      {"source_sha256": digest(wav).hex(), "title": "OC-test"})
        pair.rename(dest)


def probe_hint(log):
    """Distinguish a missing TCP connection from a failure after accept()."""
    if ("STATUS state=2 " in log and "Provider connected to TCP 50003" not in log
            and "Source bytes sent including repeat reads: 0\n" in log):
        return ("Telefon zařadil požadavek do fronty, ale spojení pro audio se nenavázalo. "
                "Zkontroluj ve firewallu PC (včetně ESETu) blokování příchozího TCP "
                "na místní port 50003 pro oc-player.exe z adresy iPhonu. ")
    return ""


def probe(phone):
    """Run on this Windows PC with a generated tone, never a library track."""
    if sys.platform != "win32":
        raise RuntimeError("The PC probe uses Windows network adapter discovery.")
    if not phone:
        print("Pouze na soukromé síti bez dalších DJ přehrávačů. Odesílá se pětisekundový tón.")
        print("Otevři OverCue Stems a povol místní síť. Prázdný vstup ukončí test.")
        phone = input("IPv4 iPhonu z Nastavení → Wi-Fi → (i) > ").strip()
        if not phone:
            return
    remote = ipaddress.IPv4Address(phone)
    if not any(remote in ipaddress.ip_network(net) for net in
               ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("use the iPhone's private LAN IPv4")
    # UDP connect chooses the route without sending a datagram.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((str(remote), 50002))
        local = ipaddress.IPv4Address(sock.getsockname()[0])
    cmd = (f"$ip=Get-NetIPAddress -AddressFamily IPv4 -IPAddress '{local}' -ErrorAction Stop; "
           "$nic=Get-NetAdapter -InterfaceIndex $ip.InterfaceIndex -ErrorAction Stop; "
           "@{mac=$nic.MacAddress;prefix=$ip.PrefixLength} | ConvertTo-Json -Compress")
    nic = json.loads(subprocess.check_output(["powershell.exe", "-NoProfile", "-Command", cmd]))
    net = ipaddress.ip_network(f"{local}/{nic['prefix']}", strict=False)
    if (not 16 <= net.prefixlen <= 30 or remote not in net or
            remote in (local, net.network_address, net.broadcast_address)):
        raise ValueError("phone and PC must be on the same isolated private /16 to /30 subnet")
    exe = OUT / "oc-player.exe"
    kit = OUT / "OCLINK"
    if not exe.exists() or not (kit / "source.info").exists() or not (OUT / "tone.sha256").is_file():
        raise FileNotFoundError("first build the host and stage the default OCLINK test kit")
    # Only the factory test tone from this checkout can be offered automatically.
    run = Path(tempfile.mkdtemp(prefix="session-", dir=OUT))
    for name in ("source.info", "source.m4a"):
        shutil.copyfile(kit / name, run / name)
    if digest(run / "source.m4a").hex() != (OUT / "tone.sha256").read_text().strip():
        raise ValueError("test tone changed")
    print(f"OverCue Stems: {remote}  |  PC: {local}  |  player 1", flush=True)
    print(f"Output: {run}", flush=True)
    with (run / "session.log").open("x", encoding="utf-8") as log:
        args = [exe, str(local), str(remote), nic["mac"].replace("-", ":"), "1", str(net.prefixlen)]
        with subprocess.Popen(args, cwd=run, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True) as proc:
            start = time.monotonic()
            try:
                for line in proc.stdout:
                    message = f"{time.monotonic() - start:7.3f}s  {line}"
                    print(message, end="", flush=True)
                    log.write(message)
                    log.flush()
                if proc.wait():
                    path = run / "session.log"
                    hint = probe_hint(path.read_text(encoding="utf-8"))
                    raise RuntimeError(f"Přenos není dokončen. {hint}Záznam je v {path}")
            except KeyboardInterrupt:
                proc.terminate()
                raise
    export_capture(run, run / "pair")
    print("Pair verified:", run / "pair")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("host")
    modes.add_parser("probe").add_argument("phone", nargs="?")
    arm = modes.add_parser("arm")
    arm.add_argument("--zig", required=True)
    kit = modes.add_parser("stage")
    kit.add_argument("destination", type=Path)
    kit.add_argument("--audio", type=Path, help="first 59 s of a local test file, default is a tone")
    export = modes.add_parser("export")
    export.add_argument("kit", type=Path)
    export.add_argument("destination", type=Path)
    opts = parser.parse_args()
    OUT.mkdir(exist_ok=True, parents=True)
    if opts.mode == "host":
        build_host(OUT / "oc-player.exe")
    elif opts.mode == "arm":
        build_arm(opts.zig, OUT / "zlib", OUT / "oc-player")
    elif opts.mode == "stage":
        stage(opts.destination, opts.audio)
        if not opts.audio and opts.destination.resolve() == OUT / "OCLINK":
            (OUT / "tone.sha256").write_text(digest(opts.destination / "source.m4a").hex())
    elif opts.mode == "probe":
        probe(opts.phone)
    else:
        export_capture(opts.kit, opts.destination)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
