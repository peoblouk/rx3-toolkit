# SPDX-License-Identifier: MPL-2.0
"""Build a one-shot or LOAD-driven RX3 1.20 image locally. Never install on a drive."""
import argparse
import io
import ipaddress
import json
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

import pycdlib

from app.firmware import firmware_image, key_source
from app.runtime import build
from scripts import overcue_link as link


def contents(image, key, paths):
    iso = pycdlib.PyCdlib()
    iso.open_fp(io.BytesIO(firmware_image.read_autoexec(image, key)))
    try:
        result = {}
        for path in paths:
            buf = io.BytesIO()
            iso.get_file_from_iso_fp(buf, rr_path=path)
            result[path] = buf.getvalue()
        return result
    finally:
        iso.close()


def encode_song(path, target):
    """Keep the entire recording. An oversize input must never become a preview."""
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", path, "-map", "0:a:0",
                    "-map_metadata", "-1", "-map_chapters", "-1", "-ac", "2", "-ar", "44100",
                    "-c:a", "aac", "-profile:a", "aac_low", "-b:a", "192k", "-movflags", "+faststart",
                    "-f", "ipod", target], check=True)
    stream, = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-ignore_editlist", "1", "-count_packets",
        "-show_streams", "-of", "json", target]))["streams"]
    packets = int(stream["nb_read_packets"])
    frames = (packets * 1024 + 587) // 588 * 1280
    if ((stream["codec_name"], stream["profile"], stream["channels"], stream["sample_rate"])
            != ("aac", "LC", 2, "44100") or not 0 < frames <= 150 * 96000 or
            not 0 < target.stat().st_size <= 8 * 1024 * 1024):
        raise ValueError("use a complete song shorter than 150 seconds")
    print(target.name, "coded frames", frames, "seconds", frames / 96000)
    return struct.pack(">I", packets) + link.digest(target)


def static_arm_binary(path):
    """Only embed a self-contained RX3 executable, never the PC build."""
    codec = path.read_bytes()
    if (codec[:6] != b"\x7fELF\x01\x01" or struct.unpack_from("<HH", codec, 16) != (2, 40)
            or struct.unpack_from("<I", codec, 36)[0] != 0x05000200):
        raise ValueError(f"expected ARM EABI5 soft-float: {path.name}")
    offset, = struct.unpack_from("<I", codec, 28)
    size, count = struct.unpack_from("<HH", codec, 42)
    if not count or size != 32 or any(struct.unpack_from("<I", codec, offset + i*size)[0] in (2, 3)
                                      for i in range(count)):
        raise ValueError(f"{path.name} must be statically linked")
    return codec


def usb_codec():
    folder = link.ROOT / "build/oc-codec"
    return {"ffmpeg": static_arm_binary(folder / "ffmpeg"),
            "COPYING.LGPLv2.1": (folder / "COPYING.LGPLv2.1").read_bytes(),
            "NOTICE.txt": (folder / "NOTICE.txt").read_bytes()}





def prepare(backup, address="auto", music=None, live=False, audio_link=False):
    if (live or audio_link) and (music or address != "auto"):
        raise ValueError("live modules require automatic USB discovery and no bench music")
    module = "overcue-live" if live else (None if audio_link else "overcue-test")
    phone = "auto" if address == "auto" else ipaddress.IPv4Address(address)
    if phone != "auto" and not 0xa9fe0100 <= int(phone) <= 0xa9fefeff:
        raise ValueError("use the current iPhone USB link-local address")
    key = key_source.stored()
    if not key:
        raise ValueError("Toolkit build key unavailable")
    old = json.loads((backup / build.MANIFEST_NAME).read_text(encoding="utf-8"))
    image = backup / "autoexec.bin"
    if link.digest(image).hex() != old["sha256"] or image.stat().st_size != old["bytes"]:
        raise ValueError("backup differs from manifest")
    if old["firmware"] != "1.20":
        raise ValueError("expected RX3 1.20 baseline")
    excluded = {"core", "audio-link"}
    if live or audio_link:
        excluded.update(("overcue-test", "overcue-live"))
    selected = [m for m in old["modules"] if m not in excluded]
    if "overcue-test" in selected or "telnet" in selected:
        raise ValueError("use a regular baseline without other bench services")
    if (music or live) and "stems" not in selected:
        selected.append("stems")
    extra = {}
    if "logo" in selected:
        names = ("rx3-logo-main.rgb565", "rx3-logo-main-light.rgb565")
        logos = contents(image, key, ["/modules/logo/" + n for n in names])
        extra["logo"] = {Path(p).name: v for p, v in logos.items()}

    # Live builds use exactly the same modules as the Windows picker. Only
    # the one-shot bench needs a temporary catalog entry.
    if live or audio_link:
        from app.runtime import live as assets
        out = Path(tempfile.mkdtemp(prefix="usb120-", dir=link.OUT))
        additions = ([assets.PHONE] if live else []) + ([assets.AUDIO] if audio_link else [])
        result = build.build_runtime("1.20", selected + additions, key, out, supplied_files=extra)
        workers, hook = assets.resources(additions)
        files = {f"/modules/{m}/{n}": data for m, items in {**extra, **workers}.items()
                 for n, data in items.items()}
        files["/modules/core/librx3_core.so"] = hook.read_bytes()
        if (contents(result.output, key, files) != files or
                result.sha256 != link.digest(result.output).hex()):
            raise ValueError("live image readback mismatch")
        return out
    with tempfile.TemporaryDirectory(dir=link.OUT) as tmp:
        root = Path(tmp)
        shutil.copytree(link.ROOT / "mod", root / "mod")
        additions = []
        if module:
            shutil.copytree(link.SRC / module, root / "mod/modules" / module)
            additions.append(module)
        (root / "app/firmware").mkdir(parents=True)
        shutil.copy2(link.ROOT / "app/firmware/firmware_image.py", root / "app/firmware")
        rev = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"],
                                      cwd=link.ROOT, text=True).strip()
        prefix = "Master-" if audio_link else ("OC-live-" if live else "USB-test-")
        (root / "mod/toolkit-version").write_text(prefix + rev, encoding="ascii")
        defs = build.discover_patches(link.ROOT, "1.20")
        rows = build._utility_rows(link.ROOT, build.resolve_patches(defs, selected))
        revisions = {m.patch_id: revision for m, _, revision in rows}
        zig = link.OUT.parent / "mobile-tools/ziglang/zig.exe"
        revisions.update(dict.fromkeys(additions, rev))
        (root / "mod/module-revisions.json").write_text(json.dumps(revisions), encoding="ascii")
        if module:
            exe = root / "oc-player"
            link.build_arm(zig, link.OUT / "zlib", exe, music=bool(music), live=live)
            extra[module] = {
                "oc-player": exe.read_bytes(),
                "ZLIB-LICENSE.txt": (link.OUT / "zlib/LICENSE").read_bytes(),
            }
        out = Path(tempfile.mkdtemp(prefix="usb120-", dir=link.OUT))
        if module == "overcue-test":
            extra[module]["phone.txt"] = (str(phone) + "\n").encode()
        if music:
            inputs = out / "oc-input"
            inputs.mkdir()
            for label, src in zip("AB", music, strict=True):
                extra["overcue-test"][label + ".info"] = encode_song(src, inputs / (label + ".aacbin"))
        elif module == "overcue-test":
            tone = link.OUT / "OCLINK/source.m4a"
            if link.digest(tone).hex() != (link.OUT / "tone.sha256").read_text().strip():
                raise ValueError("test tone changed")
            extra["overcue-test"].update({"source.m4a": tone.read_bytes(),
                                          "source.info": tone.with_suffix(".info").read_bytes()})
        result = build.build_runtime("1.20", selected + additions, key, out,
                                     root=root, supplied_files=extra)
        files = {f"/modules/{m}/{n}": data for m, items in extra.items() for n, data in items.items()}
        for name in additions:
            files[f"/modules/{name}/module.sh"] = (root / "mod/modules" / name / "module.sh").read_bytes()
        expected = [m.patch_id for m in build.resolve_patches(defs, selected)] + additions
        files["/modules/index"] = ("compatibility\n" + "\n".join(expected) + "\n").encode()
        if contents(out / "autoexec.bin", key, files) != files:
            raise ValueError("image readback mismatch")
        if result.sha256 != link.digest(out / "autoexec.bin").hex():
            raise ValueError("image hash mismatch")
        print("Verified", out)
        return out


if __name__ == "__main__":
    cmd = argparse.ArgumentParser(description=__doc__)
    cmd.add_argument("backup", type=Path)
    cmd.add_argument("phone", nargs="?", default="auto", help="optional fixed iPhone USB IPv4")
    cmd.add_argument("--music", nargs=2, type=Path, metavar=("TRACK_A", "TRACK_B"))
    cmd.add_argument("--live", action="store_true", help="LOAD-driven on-device USB conversion on either deck")
    cmd.add_argument("--audio-link", action="store_true", help="stereo master over rear USB TCP, independent of --live")
    args = cmd.parse_args()
    prepare(args.backup, args.phone, args.music, args.live, args.audio_link)
