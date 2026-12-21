# SPDX-License-Identifier: MPL-2.0
"""Module selection, pairing and USB packaging without connecting to a deck."""
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from app.runtime import build, live
from app.ui.bridge import Bridge


class LiveCatalog(unittest.TestCase):
    def test_select_independently_on_120_only(self):
        surface = Bridge()
        previous = {m.patch_id for m in build.discover_patches(None, "1.19")}
        self.assertFalse(previous.intersection(live.WORKERS))
        a = surface.mod_selection("1.20", [], live.AUDIO, True)["value"]
        self.assertEqual(set(a), {"core", live.AUDIO})
        both = surface.mod_selection("1.20", a, live.PHONE, True)["value"]
        self.assertEqual(set(both), {*a, "stems", live.PHONE})
        self.assertEqual(surface.mod_selection("1.20", both, "stems", False)["value"], a)
        with self.assertRaisesRegex(ValueError, "incompatible modules"):
            build.resolve_patches(build.discover_patches(None, "1.20"), [live.AUDIO, "samples"])

    def test_selected_files_only_and_stable_pair(self):
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, RX3_TOOLKIT_HOME=work):
            folder = Path(work)
            for name in (live.CORE, *live.WORKERS[live.PHONE], *live.WORKERS[live.AUDIO]):
                (folder / name).write_bytes(b"fixture")
            with patch.object(live, "asset_dir", return_value=folder):
                files, core = live.resources(["stems"])
                self.assertEqual((files, core), ({}, None))
                phone, _ = live.resources([live.PHONE])
                self.assertEqual(set(phone), {live.PHONE})
                self.assertFalse(live.pair_path().exists())
                audio, _ = live.resources([live.AUDIO])
                self.assertEqual(set(audio), {live.AUDIO})
                self.assertEqual(set(audio[live.AUDIO]), {"sender", "pair"})
                token = audio[live.AUDIO]["pair"]
                self.assertEqual(len(token), 64)
                self.assertEqual(token, live.pairing())
                live.pair_path().write_bytes(b"damaged")
                with self.assertRaisesRegex(ValueError, "pairing"):
                    live.pairing()
                self.assertEqual(live.pair_path().read_bytes(), b"damaged")
