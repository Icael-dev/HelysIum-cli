import io
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import helysium
from helysium._version import __version__ as SOURCE_VERSION
from helysium.utils import version as version_mod

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestCLI24TracebackHandling(unittest.TestCase):
    def test_wallpaper_nonexistent_file_exits_cleanly_without_traceback(self):
        stderr = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["helysium", "wallpaper", "-f", "/inexistant.png"]),
            redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                helysium.main()
        self.assertEqual(ctx.exception.code, 1)
        err = stderr.getvalue()
        self.assertIn("not a valid image or video", err)
        self.assertNotIn("Traceback", err)

    def test_wallpaper_print_nonexistent_file_exits_cleanly_without_traceback(self):
        stderr = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["helysium", "wallpaper", "-p", "/inexistant.png"]),
            redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                helysium.main()
        self.assertEqual(ctx.exception.code, 1)
        err = stderr.getvalue()
        self.assertIn("not a valid image or video", err)
        self.assertNotIn("Traceback", err)

    def test_wallpaper_existing_corrupt_image_exits_cleanly_without_traceback(self):
        with tempfile.TemporaryDirectory(prefix="helysium-m24-") as tmpdir:
            bad_img = Path(tmpdir) / "corrupt.png"
            bad_img.write_text("definitely not a png", encoding="utf-8")

            for flag in ("-f", "-p"):
                stderr = io.StringIO()
                with (
                    mock.patch.object(sys, "argv", ["helysium", "wallpaper", flag, str(bad_img)]),
                    mock.patch("helysium.utils.wallpaper.wallpaper_path_path", Path(tmpdir) / "path.txt"),
                    mock.patch("helysium.utils.wallpaper.wallpaper_link_path", Path(tmpdir) / "current"),
                    mock.patch("helysium.utils.wallpaper.wallpaper_thumbnail_path", Path(tmpdir) / "thumb.jpg"),
                    mock.patch("helysium.utils.wallpaper.wallpapers_cache_dir", Path(tmpdir) / "cache"),
                    mock.patch("helysium.utils.scheme.scheme_path", Path(tmpdir) / "scheme.json"),
                    redirect_stderr(stderr),
                ):
                    with self.assertRaises(SystemExit) as ctx:
                        helysium.main()
                self.assertEqual(ctx.exception.code, 1)
                err = stderr.getvalue()
                self.assertIn("not a valid image", err)
                self.assertNotIn("Traceback", err)

    def test_wallpaper_invalid_argument_exits_nonzero(self):
        stderr = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["helysium", "wallpaper", "-t", "invalid"]),
            redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                helysium.main()
        self.assertEqual(ctx.exception.code, 2)
        self.assertNotIn("Traceback", stderr.getvalue())

    def test_user_value_error_from_command_exits_cleanly(self):
        class _RaisingCommand:
            def __init__(self, _args):
                pass

            def run(self):
                raise ValueError("invalid user input")

        stderr = io.StringIO()
        fake_args = Namespace(version=False, cls=_RaisingCommand)
        with (
            mock.patch("helysium.parse_args", return_value=(mock.MagicMock(), fake_args)),
            redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                helysium.main()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("invalid user input", stderr.getvalue())
        self.assertNotIn("Traceback", stderr.getvalue())

    def test_unexpected_exception_is_not_silently_masked(self):
        class _BuggyCommand:
            def __init__(self, _args):
                pass

            def run(self):
                raise RuntimeError("unexpected internal failure")

        fake_args = Namespace(version=False, cls=_BuggyCommand)
        with mock.patch("helysium.parse_args", return_value=(mock.MagicMock(), fake_args)):
            with self.assertRaises(RuntimeError) as ctx:
                helysium.main()
        self.assertIn("unexpected internal failure", str(ctx.exception))


class TestCLI24VersionSynchronization(unittest.TestCase):
    def test_source_version_is_valid_semver_and_exported(self):
        self.assertRegex(SOURCE_VERSION, r"^\d+\.\d+\.\d+$")
        self.assertEqual(helysium.__version__, SOURCE_VERSION)

    def test_pyproject_points_to_single_version_source(self):
        pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertIn("version", pyproject["project"].get("dynamic", []))
        self.assertEqual(
            pyproject["tool"]["hatch"]["version"]["path"],
            "src/helysium/_version.py",
        )

    def test_pkgbuild_version_matches_source_version_and_guards_mismatch(self):
        pkgbuild = (REPO_ROOT / "packaging" / "arch" / "PKGBUILD").read_text(encoding="utf-8")
        pkgver_match = re.search(r"^pkgver=([^\s]+)$", pkgbuild, re.M)
        pkgrel_match = re.search(r"^pkgrel=(\d+)$", pkgbuild, re.M)
        self.assertIsNotNone(pkgver_match, "PKGBUILD missing pkgver")
        self.assertIsNotNone(pkgrel_match, "PKGBUILD missing numeric pkgrel")
        self.assertEqual(pkgver_match.group(1), SOURCE_VERSION)
        self.assertGreaterEqual(int(pkgrel_match.group(1)), 1)
        self.assertIn("src/helysium/_version.py", pkgbuild)

        if shutil.which("makepkg"):
            srcinfo = subprocess.check_output(
                ["makepkg", "--printsrcinfo"],
                cwd=REPO_ROOT / "packaging" / "arch",
                text=True,
            )
            self.assertIn(f"pkgver = {SOURCE_VERSION}", srcinfo)

    def test_cli_version_output_includes_application_version(self):
        out = io.StringIO()
        with (
            mock.patch.object(version_mod, "print_packages"),
            mock.patch.object(version_mod, "print_dots_version"),
            mock.patch.object(version_mod, "_print_shell_version"),
            mock.patch.object(version_mod, "_print_quickshell_version"),
            mock.patch("helysium.utils.version.config_dir", Path("/nonexistent/cli24")),
            redirect_stdout(out),
        ):
            version_mod.print_version()
        self.assertIn(f"HelysIum-cli: {SOURCE_VERSION}", out.getvalue())

    def test_install_sh_forces_clean_rebuild_with_makepkg_Cfsi(self):
        script = (REPO_ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn("makepkg -Cfsi", script)


if __name__ == "__main__":
    unittest.main()
