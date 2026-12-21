# SPDX-License-Identifier: MPL-2.0
"""Prepare a playable WAV and its direct AAC input locally. No separation on PC."""
import argparse
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import wave

from scripts.overcue_usb import encode_song, link


def stage(root, label, aac, info):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", label):
        raise ValueError("use 1-48 ASCII letters, numbers, - or _")
    if len(info) != 36 or link.digest(aac) != info[4:] or not 0 < aac.stat().st_size <= 8 * 1024**2:
        raise ValueError("invalid direct AAC input")
    packets, = struct.unpack(">I", info[:4])
    frames = ((packets * 1024 + 587) // 588) * 588
    if not 4410 <= frames <= 150 * 44100:
        raise ValueError("song must fit the 150 s direct profile, including padding")

    # Retain AAC priming. On OverCue 1.0.2 (57) the returned 96 kHz mix
    # lags by ~29.5 samples at 44.1 kHz. The worker independently compares
    # every returned frame to this reference before it can enable the pads.
    pcm = subprocess.check_output([
        "ffmpeg", "-v", "error", "-xerror", "-nostdin", "-ignore_editlist", "1",
        "-i", aac, "-map", "0:a:0", "-af",
        "aresample=88200,adelay=59S:all=1,aresample=44100,volume=0.5",
        "-ac", "2", "-ar", "44100", "-f", "s16le", "-"])
    # FFmpeg may trim the final AAC packet. OverCue includes its padding
    # and rounds up once more to a multiple of 588 stereo frames.
    if not (frames - 1024 - 587) * 4 <= len(pcm) <= (frames + 30) * 4:
        raise ValueError("AAC decode length disagrees with coded duration")
    folder = root / "RX3_RUNTIME/oc-live"
    (folder / "cache").mkdir(parents=True, exist_ok=True)
    (root / "OC LINK").mkdir(exist_ok=True)
    wav = root / "OC LINK" / (label + ".wav")
    inputs = [folder / (label + ext) for ext in (".aacbin", ".info", ".sha")]
    if any(path.exists() for path in [wav, *inputs]):
        raise FileExistsError(label)
    with tempfile.TemporaryDirectory(dir=root) as work:
        ref = Path(work) / "reference.wav"
        with wave.open(str(ref), "wb") as w:
            w.setparams((2, 2, 44100, frames, "NONE", "not compressed"))
            w.writeframes(pcm[:frames * 4].ljust(frames * 4, b"\0"))
        digest = link.digest(ref)
        for data, target in zip((aac.read_bytes(), info, digest.hex().encode()), inputs, strict=True):
            with target.open("xb") as f:
                f.write(data)
        with ref.open("rb") as src, wav.open("xb") as target:
            shutil.copyfileobj(src, target)
    if link.digest(wav) != digest or link.digest(inputs[0]) != info[4:]:
        raise IOError("staged input verification failed")
    print(label, frames, "frames", digest.hex())
    return wav


def prepare_track(source, output, label):
    with tempfile.TemporaryDirectory() as work:
        aac = Path(work) / "song.m4a"
        return stage(output, label, aac, encode_song(source, aac))


if __name__ == "__main__":
    cmd = argparse.ArgumentParser(description=__doc__)
    cmd.add_argument("source", type=Path)
    cmd.add_argument("output", type=Path)
    cmd.add_argument("label")
    args = cmd.parse_args()
    prepare_track(args.source, args.output, args.label)
