# SPDX-License-Identifier: MPL-2.0
"""Build standalone Windows and ARM assets for Toolkit. Never stage pairing data here."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from app.runtime import build, live
from scripts import overcue_link as link
from scripts.overcue_usb import static_arm_binary, usb_codec


def prepare():
    root = link.ROOT
    audio = root / "native/audio-link"
    modules = root / "mod/modules"
    build_dir = root / "build"
    zig = build_dir / "mobile-tools/ziglang/zig.exe"
    zlib = link.OUT / "zlib"
    out = live.asset_dir()
    out.mkdir(parents=True, exist_ok=True)
    core = next(p for p in build.discover_patches(root, "1.20") if p.patch_id == "core")
    normal = build_dir / "prebuilt" / live.CORE
    normal.parent.mkdir(exist_ok=True)
    hook = core.arm_hook
    sources = tuple(modules / name for name in hook.sources)
    source = core.directory / hook.source
    with tempfile.TemporaryDirectory(dir=build_dir) as temporary:
        stage = Path(temporary)
        build.compile_arm_hook(source, normal, sources=sources)
        build.compile_arm_hook(source, stage / live.CORE, live_modules=True,
                               sources=(*sources, modules / "audio-link/audio_link_module.c"))
        extra = (build._undefined_elf32_symbols((stage / live.CORE).read_bytes())
                 - build._undefined_elf32_symbols(normal.read_bytes()))
        if extra:
            raise RuntimeError(f"Unexpected live core imports: {extra}")
        subprocess.run([zig, "cc", "-target", "arm-linux.3.0.101-musleabi", "-mcpu=cortex_a9",
                        "-mfloat-abi=softfp", "-static", "-s", "-std=gnu11", "-O2",
                        "-Wall", "-Wextra", "-Werror", audio / "sender.c", "-o", stage / "sender"], check=True)
        link.build_arm(zig, zlib, stage / "oc-player", live=True)
        for binary in ("sender", "oc-player"):
            static_arm_binary(stage / binary)
        for name, data in usb_codec().items():
            (stage / name).write_bytes(data)
        shutil.copyfile(zlib / "LICENSE", stage / "ZLIB-LICENSE.txt")
        subprocess.run(["gcc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                        "-shared", "-static-libgcc", audio / "wasapi.c", "-o", stage / "wasapi.dll",
                        "-lole32", "-lwinmm"], check=True)
        for name in (live.CORE, "wasapi.dll", *live.WORKERS[live.AUDIO], *live.WORKERS[live.PHONE]):
            os.replace(stage / name, out / name)
    print(f"Windows live resources: {out}")
    print(f"RX3_PREBUILT_HOOK={normal}")


if __name__ == "__main__":
    prepare()
