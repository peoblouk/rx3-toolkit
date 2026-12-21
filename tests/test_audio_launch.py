# SPDX-License-Identifier: MPL-2.0
"""Exercise the actual shell hooks without a device or USB mount."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("sh"), "POSIX shell required")
class AudioLaunch(unittest.TestCase):
    def test_isolated_launch_and_missing_assets(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            shutil.copyfile(ROOT / "mod/lib/module-api.sh", folder / "api.sh")
            script = (ROOT / "mod/modules/audio-link/module.sh").read_text()
            script = script.replace("/proc/mounts", '"$USB/mounts"')
            script = script.replace("/dev/shm/rx3audio.", '"$USB"/ram/rx3audio.')
            script = script.replace("/mnt/iso/modules/audio-link/", '"$USB"/iso/')
            (folder / "module.sh").write_bytes(script.encode())
            result = subprocess.run(["sh", "-ec", r"""
                . ./api.sh
                . ./module.sh
                USB=$(pwd)
                OUT="$USB/runtime"
                say() { :; }
                rbp_environment_value() { :; }
                NEW=$$
                mkdir runtime ram iso
                echo 'shm /dev/shm tmpfs rw,relatime 0 0' > mounts
                run_hooks "$PREPARE_HOOKS"
                [ -z "$audio_dir" ]
                grep 'Cannot stage' "$OUT/audio-link.log"
                printf '%064d' 0 > iso/pair
                printf '%s\n' '#!/bin/sh' 'test "$1" = "$RX3_AUDIO_DIR" && test -r "$1/pair" && echo "sender $2" >&2' > iso/sender
                run_hooks "$PREPARE_HOOKS"
                [ -d "$RX3_AUDIO_DIR" ]
                run_hooks "$POST_LAUNCH_HOOKS"
                wait "$!"
                grep "sender $NEW" "$OUT/audio-link.log"
                [ ! -d "$RX3_AUDIO_DIR" ]
            """], cwd=folder, capture_output=True, timeout=15, text=True)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
