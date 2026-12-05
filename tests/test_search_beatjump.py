# SPDX-License-Identifier: MPL-2.0
"""Behavioral tests for the physical SEARCH Beat Jump module."""
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

from app.runtime.build import _utility_rows, discover_patches, resolve_patches


ROOT = pathlib.Path(__file__).resolve().parents[1]


class SearchBeatJumpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        compiler = shutil.which("gcc") or shutil.which("clang") or shutil.which("cc")
        if not compiler:
            raise unittest.SkipTest("a host C compiler is required")
        cls.temporary = tempfile.TemporaryDirectory()
        executable_name = "test-search-beatjump.exe" if os.name == "nt" else "test-search-beatjump"
        cls.executable = pathlib.Path(cls.temporary.name) / executable_name
        subprocess.run(
            [
                compiler,
                "-std=c11",
                "-Wall",
                "-Wextra",
                "-Werror",
                str(ROOT / "tests/test_search_beatjump.c"),
                "-o",
                str(cls.executable),
            ],
            check=True,
            capture_output=True,
            text=True,
        )

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def run_scenario(self, scenario, enabled=True):
        environment = os.environ.copy()
        if enabled:
            environment["RX3_SEARCH_BEATJUMP"] = "1"
        else:
            environment.pop("RX3_SEARCH_BEATJUMP", None)
        subprocess.run(
            [str(self.executable), scenario],
            check=True,
            capture_output=True,
            text=True,
            env=environment,
        )

    def test_press_direction_deck_hold_release_and_search_suppression(self):
        self.run_scenario("active")

    def test_disabled_module_does_not_install_hooks(self):
        self.run_scenario("disabled", enabled=False)

    def test_first_hook_guard_failure_keeps_module_inactive(self):
        self.run_scenario("first-failure")

    def test_second_hook_failure_rolls_back_first_hook(self):
        self.run_scenario("second-failure")

    def test_failed_rollback_retains_trampoline_until_retry(self):
        self.run_scenario("rollback-failure")

    def test_stop_restores_both_hooks_before_releasing_trampolines(self):
        self.run_scenario("stop-failure")

    def test_module_is_optional_and_available_for_declared_firmwares(self):
        definitions = discover_patches(ROOT)
        module = next(item for item in definitions if item.patch_id == "search-beatjump")
        core = next(item for item in definitions if item.patch_id == "core")
        self.assertFalse(module.default)
        self.assertEqual(module.firmwares, ("1.19", "1.20"))
        self.assertIn("core", module.requires)
        self.assertIn("rx3_search_beatjump_module.c", module.build_files)
        self.assertIn(
            "search-beatjump/rx3_search_beatjump_module.c",
            core.arm_hook.sources,
        )

    def test_module_name_is_accepted_for_utility(self):
        definitions = discover_patches(ROOT)
        selected = resolve_patches(definitions, ["search-beatjump"])
        rows = _utility_rows(selected)
        self.assertIn(
            ("search-beatjump", "SEARCH ONE-BAR BEAT JUMP"),
            [(patch.patch_id, label) for patch, label in rows],
        )

    def test_module_switch_updates_rbp_environment_and_restart(self):
        module_script = (
            ROOT / "mod/modules/search-beatjump/module.sh"
        ).read_text(encoding="utf-8")
        self.assertIn('module_export RX3_SEARCH_BEATJUMP 1', module_script)
        self.assertIn('module_export RX3_SEARCH_BEATJUMP 0', module_script)
        self.assertGreaterEqual(module_script.count("request_rbp_restart"), 2)


if __name__ == "__main__":
    unittest.main()
