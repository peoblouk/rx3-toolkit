# SPDX-License-Identifier: MPL-2.0
"""Prepared USB workers and the per-user pairing used by both Windows entry points."""
from pathlib import Path
import os
import re
import secrets
import sys
import tempfile

from app.firmware import key_source

AUDIO = "audio-link"
PHONE = "overcue-live"
WORKERS = {AUDIO: ("sender",), PHONE: ("oc-player", "ffmpeg", "NOTICE.txt",
                                      "COPYING.LGPLv2.1", "ZLIB-LICENSE.txt")}
CORE = "librx3_core.so"


def asset_dir() -> Path:
    if hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "resources/live"
    return Path(__file__).resolve().parents[2] / "build/live"


def pair_path() -> Path:
    return key_source.directory() / "audio-link" / "pair"


def _token(path):
    data = path.read_bytes()
    if not re.fullmatch(b"[a-f0-9]{64}", data):
        raise ValueError("Invalid Master TCP pairing file. Restore the original pairing before building.")
    return data


def pairing() -> bytes:
    """Create on the first selected build. Never distribute a PC's token with the EXE."""
    path = pair_path()
    if path.exists():
        return _token(path)
    legacy = Path(__file__).resolve().parents[2] / "build/audio-link/pair"
    migrate = not hasattr(sys, "_MEIPASS") and not os.getenv("RX3_TOOLKIT_HOME") and legacy.is_file()
    token = _token(legacy) if migrate else secrets.token_hex(32).encode("ascii")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Publish only a fully written file, even if two Toolkit windows build at once.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(token)
    try:
        try:
            if os.name == "nt":
                # Windows rename is exclusive and also works without hard links.
                os.rename(f.name, path)
            else:
                os.link(f.name, path)
        except FileExistsError:
            pass
    finally:
        Path(f.name).unlink(missing_ok=True)
    return _token(path)


def resources(selected):
    """Include only selected workers. The PC DLL is never shipped to the player."""
    enabled = set(selected).intersection(WORKERS)
    if not enabled:
        return {}, None
    folder = asset_dir()
    core = folder / CORE
    if not core.is_file():
        raise ValueError("Missing live modules. Run python -m scripts.build_live or use the Windows Toolkit release.")
    files = {name: {n: (folder / n).read_bytes() for n in WORKERS[name]} for name in enabled}
    if AUDIO in files:
        files[AUDIO]["pair"] = pairing()
    return files, core
