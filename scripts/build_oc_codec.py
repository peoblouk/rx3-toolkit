# SPDX-License-Identifier: MPL-2.0
"""Build a file-only, static FFmpeg for the RX3 on Windows with Git Bash, GNU Make
(gmake.exe), tar.exe and the same Zig 0.14.1 installation as overcue_link.py.
Run python -m scripts.build_oc_codec. The upstream source stays under build/.
"""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import struct
import subprocess
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build/oc-codec"
ZIG = ROOT / "build/mobile-tools/ziglang"
VERSION = "7.1.3"
SRC = OUT / f"ffmpeg-{VERSION}"
TAR = OUT / f"{SRC.name}.tar.xz"
URL = f"https://ffmpeg.org/releases/{TAR.name}"
SHA = "f0bf043299db9e3caacb435a712fc541fbb07df613c4b893e8b77e67baf3adbe"
CONFIG = """--disable-everything
--disable-autodetect
--enable-cross-compile
--target-os=linux
--arch=arm
--cpu=cortex_a9
--cc='zig cc -target arm-linux.3.0.101-musleabi -mcpu=cortex_a9 -static'
--ar='zig ar'
--ranlib='zig ranlib'
--nm=nm
--strip='zig objcopy --strip-all'
--disable-stripping
--extra-ldflags='-static -s'
--disable-asm
--disable-debug
--disable-doc
--disable-network
--disable-shared
--enable-static
--disable-avdevice
--disable-swscale
--disable-postproc
--disable-programs
--enable-ffmpeg
--enable-pthreads
--enable-protocol=file
--enable-demuxer=mp3,wav,flac,aiff,mov,aac,pcm_s16le
--enable-decoder=pcm_s16le,pcm_s24le,pcm_s16be,pcm_s24be,pcm_s32le,pcm_s32be,pcm_f32le,pcm_f32be,mp3float,flac,alac,aac
--enable-parser=mpegaudio,aac,flac
--enable-encoder=aac,pcm_s16le
--enable-muxer=ipod,pcm_s16le,wav
--enable-filter=aresample,aformat,atrim,asetpts,anull,abuffer,abuffersink,volume,adelay,apad
--enable-small
--disable-iconv
--disable-bzlib
--disable-zlib
--disable-lzma""".replace("\n", " ")


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def build():
    OUT.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    bash = Path(env.get("ProgramFiles", r"C:\Program Files")) / "Git/usr/bin"
    env["PATH"] = os.pathsep.join((str(ZIG), str(bash), env["PATH"]))
    if subprocess.check_output([ZIG / "zig.exe", "version"]).strip() != b"0.14.1":
        raise RuntimeError("expected Zig 0.14.1")
    if not TAR.exists():
        urllib.request.urlretrieve(URL, TAR)
    if digest(TAR) != SHA:
        raise ValueError(f"source digest mismatch at {TAR}")
    # Re-extract unmodified upstream sources and force a full rebuild.
    subprocess.run(["tar.exe", "-xf", TAR], cwd=OUT, check=True)
    subprocess.run([bash / "bash.exe", "-c", "export LC_ALL=C; ./configure " + CONFIG],
                   env=env, cwd=SRC, check=True)
    # Keep the EABI soft-float calling convention but emit hardware VFP
    # instructions. The default Zig musleabi float helpers are too costly.
    subprocess.run(["gmake.exe", "-B", "-j8", "V=1", "SHELL=sh.exe",
                    "ECFLAGS=-mfloat-abi=softfp -O2", "ffmpeg_g"], env=env, cwd=SRC, check=True)


def publish():
    if digest(TAR) != SHA:
        raise ValueError("unexpected source archive")
    config = (SRC / "config.h").read_text()
    components = (SRC / "config_components.h").read_text()
    checks = ["STATIC 1", "SHARED 0", "NETWORK 0", "GPL 0", "NONFREE 0", "VERSION3 0"]
    if any(f"#define CONFIG_{flag}\n" not in config for flag in checks):
        raise ValueError("unexpected build configuration")
    protocols = (SRC / "libavformat/protocol_list.c").read_text()
    if protocols.count("&ff_") != 1 or "&ff_file_protocol" not in protocols:
        raise ValueError("expected file-only I/O")
    for group, names in {
        "DEMUXER": "MP3 WAV AIFF MOV FLAC AAC PCM_S16LE",
        "DECODER": "MP3FLOAT AAC FLAC ALAC PCM_S16LE PCM_S16BE PCM_S24LE PCM_S24BE",
        "ENCODER": "AAC PCM_S16LE",
        "MUXER": "IPOD PCM_S16LE WAV",
        "FILTER": "ARESAMPLE AFORMAT ATRIM ASETPTS ADELAY VOLUME APAD",
    }.items():
        for name in names.split():
            if f"#define CONFIG_{name}_{group} 1\n" not in components:
                raise ValueError(f"missing {name} {group}")
    elf = (SRC / "ffmpeg_g").read_bytes()
    if (elf[:6] != b"\x7fELF\x01\x01" or struct.unpack_from("<HH", elf, 16) != (2, 40)
            or struct.unpack_from("<I", elf, 36)[0] != 0x05000200):
        raise ValueError("expected 32-bit ARM EABI5")
    start, = struct.unpack_from("<I", elf, 28)
    stride, count = struct.unpack_from("<HH", elf, 42)
    types = {struct.unpack_from("<I", elf, start + i * stride)[0] for i in range(count)}
    if 1 not in types or types.intersection({2, 3}):
        raise ValueError("expected a static ELF without an interpreter")
    shutil.copyfile(SRC / "COPYING.LGPLv2.1", OUT / "COPYING.LGPLv2.1")
    notice = (f"FFmpeg {VERSION}, copyright the FFmpeg developers. LGPL 2.1 or later.\n"
              f"Upstream source (unmodified): {URL}\nSHA-256: {SHA}\n"
              "Build recipe: scripts/build_oc_codec.py with Zig 0.14.1.\n"
              "This standalone executable uses static musl and Zig runtime code.\n\n")
    for filename in (ZIG / "lib/libc/musl/COPYRIGHT", ZIG / "LICENSE"):
        notice += filename.read_text(encoding="utf-8") + "\n"
    (OUT / "NOTICE.txt").write_text(notice, encoding="utf-8", newline="\n")
    shutil.copyfile(SRC / "ffmpeg_g", OUT / "ffmpeg")
    print("Verified static ARM FFmpeg", len(elf), "bytes", digest(OUT / "ffmpeg"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-build", action="store_true", help="reuse the compiled source tree")
    if not parser.parse_args().verify_build:
        build()
    publish()
