import contextlib
import io
import sys
import tempfile
import tomllib
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from helysium.subcommands import toggle
from helysium.utils import wallpaper


class TestSdistIncludesLegalNotices(unittest.TestCase):
    def test_pyproject_sdist_includes_license_notice_and_core_files(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        pyproj = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
        included = set(pyproj["tool"]["hatch"]["build"]["targets"]["sdist"]["only-include"])
        for required in ("src", "completions", "README.md", "LICENSE", "NOTICE"):
            self.assertIn(required, included)
        self.assertNotIn("tests", included)


class TestToggleEquibopCanonical(unittest.TestCase):
    def test_default_communication_key_is_equibop(self) -> None:
        with (
            mock.patch("helysium.subcommands.toggle.get_config", return_value={}),
            mock.patch("helysium.subcommands.toggle.shutil.which", side_effect=lambda b: "/usr/bin/equibop" if b == "equibop" else None),
        ):
            cmd = toggle.Command(Namespace(workspace="communication"))
        self.assertIn("equibop", cmd.cfg["communication"])
        self.assertNotIn("discord", cmd.cfg["communication"])
        self.assertEqual(cmd.cfg["communication"]["equibop"]["command"], ["equibop"])

    def test_equibop_toggle_falls_back_to_discord_when_only_discord_installed(self) -> None:
        with (
            mock.patch("helysium.subcommands.toggle.get_config", return_value={}),
            mock.patch("helysium.subcommands.toggle.shutil.which", side_effect=lambda b: "/usr/bin/discord" if b == "discord" else None),
        ):
            cmd = toggle.Command(Namespace(workspace="communication"))
        self.assertEqual(cmd.cfg["communication"]["equibop"]["command"], ["discord"])
        self.assertIn({"class": "discord"}, cmd.cfg["communication"]["equibop"]["match"])


class TestWallpaperFfmpegDependencyGuards(unittest.TestCase):
    def test_get_size_video_missing_ffprobe_exits_cleanly_with_arch_package_hint(self) -> None:
        stderr = io.StringIO()
        with (
            mock.patch("helysium.utils.deps.shutil.which", return_value=None),
            contextlib.redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                wallpaper.get_size(Path("/tmp/demo.mp4"))
        self.assertEqual(ctx.exception.code, 1)
        out = stderr.getvalue()
        self.assertIn("ffprobe", out)
        self.assertIn("install Arch package 'ffmpeg'", out)

    def test_extract_first_frame_video_missing_ffmpeg_exits_cleanly_with_arch_package_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vid = Path(tmp) / "demo.mp4"
            vid.write_bytes(b"fake video bytes")
            cache_dir = Path(tmp) / "cache"
            stderr = io.StringIO()
            with (
                mock.patch.object(wallpaper, "wallpapers_cache_dir", cache_dir),
                mock.patch("helysium.utils.deps.shutil.which", return_value=None),
                contextlib.redirect_stderr(stderr),
            ):
                with self.assertRaises(SystemExit) as ctx:
                    wallpaper.extract_first_frame(vid)
        self.assertEqual(ctx.exception.code, 1)
        out = stderr.getvalue()
        self.assertIn("ffmpeg", out)
        self.assertIn("install Arch package 'ffmpeg'", out)

    def test_static_image_wallpaper_works_without_ffmpeg_or_ffprobe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            img_path = Path(tmp) / "wall.png"
            Image.new("RGB", (32, 16), color=(10, 20, 30)).save(img_path, "PNG")
            with mock.patch("helysium.utils.deps.shutil.which", return_value=None):
                self.assertEqual(wallpaper.get_size(img_path), (32, 16))


if __name__ == "__main__":
    unittest.main()
