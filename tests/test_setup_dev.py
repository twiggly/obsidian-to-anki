import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import setup_dev


@unittest.skipUnless(os.name == "posix", "The iCloud layout uses POSIX symlinks")
class DevelopmentSetupTests(unittest.TestCase):
    def setUp(self):
        self.project = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.env = self.project / ".venv"
        self.env.mkdir()
        self.lib = self.env / "lib"
        self.local = self.env / "lib.nosync"

    def test_recreating_the_environment_restores_the_link_before_installation(self):
        # Exercise a real interpreter without downloading any dependencies.
        run = subprocess.run

        def offline(command, **kwargs):
            self.assertEqual(self.lib.readlink(), Path("lib.nosync"))
            if "venv" in command:
                return run([*command[:-1], "--without-pip", self.env], **kwargs)
            if "pip" in command:
                self.assertIn(".[dev]", command)
                self.assertTrue(list(self.local.glob("python*/site-packages")))
                return
            self.assertNotEqual(Path(kwargs["cwd"]), self.project)
            self.assertNotIn("PYTHONPATH", kwargs["env"])
            self.assertEqual(command, [self.env / "bin/obsidian-to-anki", "--help"])

        with (
            patch.object(sys, "platform", "darwin"),
            patch.object(setup_dev.subprocess, "run", side_effect=offline) as invoke,
        ):
            for _ in range(2):
                shutil.rmtree(self.env)
                setup_dev.setup(self.project)
                self.assertEqual(invoke.call_count, 3)
                invoke.reset_mock()

    def test_existing_packages_survive_conversion_and_repeated_setup(self):
        self.lib.mkdir()
        package = self.lib / "installed"
        package.write_bytes(b"existing package")
        original = self.lib.stat().st_ino
        for _ in range(2):
            setup_dev.prepare_macos_lib(self.env)
            self.assertNotEqual(self.local.stat().st_ino, original)
            self.assertEqual(package.read_bytes(), b"existing package")
            self.assertTrue(package.samefile(self.local / "installed"))

    @unittest.skipUnless(sys.platform == "darwin", "macOS file flags")
    def test_migration_clears_hidden_directory_flags_without_following_links(self):
        site = self.lib / "python3.15/site-packages"
        site.mkdir(parents=True)
        startup = site / "other.pth"
        startup.touch()
        outside = self.project / "outside"
        outside.mkdir()
        (site / "linked").symlink_to(outside, target_is_directory=True)
        for item in (self.lib, site, startup, outside):
            os.chflags(item, stat.UF_HIDDEN)
        setup_dev.prepare_macos_lib(self.env)
        for folder in (self.local, site):
            self.assertFalse(folder.stat().st_flags & stat.UF_HIDDEN)
        self.assertTrue((site / "linked").is_symlink())
        for item in (startup, outside):
            self.assertTrue(item.stat().st_flags & stat.UF_HIDDEN)

    def test_failed_copy_does_not_replace_the_original_library(self):
        self.lib.mkdir()
        marker = self.lib / "installed"
        marker.touch()
        with patch.object(setup_dev, "copy_library", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                setup_dev.prepare_macos_lib(self.env)
        self.assertTrue(marker.is_file())
        self.assertFalse(self.local.exists())

    def test_failed_link_creation_restores_the_previous_library(self):
        self.lib.mkdir()
        marker = self.lib / "installed"
        marker.touch()
        with patch.object(Path, "symlink_to", side_effect=OSError("no symlinks")):
            with self.assertRaisesRegex(OSError, "no symlinks"):
                setup_dev.prepare_macos_lib(self.env)
        self.assertTrue(marker.is_file())
        self.assertFalse(self.local.exists())

    def test_collisions_and_unexpected_links_are_left_untouched(self):
        self.lib.mkdir()
        self.local.mkdir()
        with self.assertRaises(SystemExit):
            setup_dev.prepare_macos_lib(self.env)
        self.assertTrue(self.local.is_dir())
        self.lib.rmdir()
        self.lib.symlink_to("foreign")
        with self.assertRaises(SystemExit):
            setup_dev.prepare_macos_lib(self.env)
        self.assertEqual(self.lib.readlink(), Path("foreign"))

    def test_unknown_directory_is_preserved(self):
        marker = self.env / "important"
        marker.touch()
        with self.assertRaises(SystemExit):
            setup_dev.setup(self.project)
        self.assertEqual(list(self.env.iterdir()), [marker])

    def test_other_platforms_use_the_standard_layout(self):
        with (
            patch.object(sys, "platform", "linux"),
            patch.object(setup_dev.subprocess, "run") as invoke,
        ):
            setup_dev.setup(self.project)
        self.assertEqual(invoke.call_args_list[0].args[0][-2:], ["venv", self.env])
        self.assertFalse(self.lib.is_symlink())
        self.assertFalse(self.local.exists())
