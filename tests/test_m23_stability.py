import io
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock
from urllib.error import URLError

import helysium
from helysium.parser import parse_args
from helysium.subcommands import emoji, record, uninstall
from helysium.utils.dots.manifest import Manifest
from helysium.utils.dots.packages import PackageError
from helysium.utils.dots.state import DotsState

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestCLI23StabilityFixes(unittest.TestCase):
    def test_wallpaper_threshold_parses_as_float_and_rejects_invalid(self):
        with mock.patch.object(sys, "argv", ["helysium", "wallpaper", "-r", "/tmp", "-t", "0.5"]):
            _, args = parse_args()
        self.assertIsInstance(args.threshold, float)
        self.assertEqual(args.threshold, 0.5)

        stderr = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["helysium", "wallpaper", "-t", "not-a-float"]),
            redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                parse_args()
        self.assertEqual(ctx.exception.code, 2)

    def test_main_handles_value_error_without_traceback(self):
        stderr = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["helysium", "wallpaper", "-f", "/nonexistent/path with spaces.png"]),
            redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                helysium.main()
        self.assertEqual(ctx.exception.code, 1)
        err = stderr.getvalue()
        self.assertIn("not a valid image or video", err)
        self.assertNotIn("Traceback", err)

    def test_record_region_rejects_trailing_garbage(self):
        cmd = record.Command(Namespace(region="100x100+0+0;evil", sound=False, pause=False, clipboard=False))
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            with (
                mock.patch("helysium.subcommands.record.recording_state_dir", tmp_path),
                mock.patch("helysium.subcommands.record.recording_session_path", tmp_path / "session.json"),
                mock.patch("helysium.subcommands.record.recording_lock_path", tmp_path / "record.lock"),
                mock.patch("helysium.subcommands.record.recording_last_error_path", tmp_path / "last_error.json"),
                mock.patch("helysium.subcommands.record.require_binary", return_value="/usr/bin/gpu-screen-recorder"),
                mock.patch("helysium.subcommands.record.hypr.message", return_value=[]),
            ):
                with self.assertRaises(ValueError) as ctx:
                    cmd.start()
        self.assertIn("Invalid region", str(ctx.exception))

    def test_emoji_fetch_handles_network_error_cleanly(self):
        cmd = emoji.Command(Namespace(picker=False, fetch=True))
        stderr = io.StringIO()
        with (
            mock.patch("helysium.subcommands.emoji.urlopen", side_effect=URLError("offline")),
            redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                cmd.fetch_emojis()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("failed to fetch emoji data", stderr.getvalue())
        self.assertNotIn("Traceback", stderr.getvalue())

    def test_uninstall_handles_package_installer_error_cleanly(self):
        state = DotsState(
            applied_rev="abc1234",
            enabled_components=["extras"],
            packages={"helysium-only": "helysium-only"},
        )
        manifest = Manifest.parse('[[components]]\nname = "extras"\ndefault = false\npackages = ["helysium-only"]\n')
        cmd = uninstall.Command(
            Namespace(component=["extras"], all=False, dry_run=False, aur_helper="yay", noconfirm=False)
        )
        stderr = io.StringIO()
        with (
            mock.patch("helysium.subcommands.uninstall.DotsState.load", return_value=state),
            mock.patch("helysium.subcommands.uninstall._load_local_manifest", return_value=manifest),
            mock.patch("helysium.subcommands.uninstall.confirm", return_value=True),
            mock.patch(
                "helysium.subcommands.uninstall.PackageInstaller.get",
                side_effect=PackageError("installation of AUR helper 'yay' was not confirmed"),
            ),
            redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                cmd.run()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("not confirmed", stderr.getvalue())
        self.assertNotIn("Traceback", stderr.getvalue())

    def test_zsh_completion_includes_version_shell_kill_and_record_pause(self):
        comp = (REPO_ROOT / "completions" / "_helysium").read_text(encoding="utf-8")
        self.assertIn("--version", comp)
        self.assertIn("--kill", comp)
        self.assertIn("--pause", comp)


if __name__ == "__main__":
    unittest.main()
