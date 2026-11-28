import contextlib
import io
import re
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from helysium.subcommands import doctor
from helysium.utils import deps


class TestAurHelperDetection(unittest.TestCase):
    def test_detects_yay_when_available(self) -> None:
        with mock.patch(
            "helysium.utils.deps.shutil.which",
            side_effect=lambda b: f"/usr/bin/{b}" if b in ("yay", "paru") else None,
        ):
            self.assertEqual(deps.detect_aur_helper(), "yay")

    def test_detects_paru_when_yay_absent(self) -> None:
        with mock.patch(
            "helysium.utils.deps.shutil.which",
            side_effect=lambda b: "/usr/bin/paru" if b == "paru" else None,
        ):
            self.assertEqual(deps.detect_aur_helper(), "paru")

    def test_returns_none_when_no_aur_helper_installed(self) -> None:
        with mock.patch("helysium.utils.deps.shutil.which", return_value=None):
            self.assertIsNone(deps.detect_aur_helper())


class TestDependencySourceHints(unittest.TestCase):
    def test_official_package_hint_uses_pacman(self) -> None:
        hint = deps.package_install_hint("python-pillow")
        self.assertIn("official Arch package 'python-pillow'", hint)
        self.assertIn("sudo pacman -S python-pillow", hint)

    def test_aur_package_hint_uses_detected_helper(self) -> None:
        hint_yay = deps.package_install_hint("python-materialyoucolor", aur_helper="yay")
        self.assertIn("AUR package 'python-materialyoucolor'", hint_yay)
        self.assertIn("yay -S python-materialyoucolor", hint_yay)

        hint_paru = deps.package_install_hint("python-materialyoucolor", aur_helper="paru")
        self.assertIn("paru -S python-materialyoucolor", hint_paru)

    def test_aur_package_hint_without_helper_provides_manual_makepkg_steps(self) -> None:
        with mock.patch("helysium.utils.deps.shutil.which", return_value=None):
            hint = deps.package_install_hint("python-materialyoucolor")
        self.assertIn("AUR package 'python-materialyoucolor'", hint)
        self.assertIn("no AUR helper detected", hint)
        self.assertIn("https://aur.archlinux.org/python-materialyoucolor.git", hint)
        self.assertIn("makepkg -si", hint)

    def test_doctor_reports_aur_source_and_helper_guidance_for_missing_materialyoucolor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stdout = io.StringIO()

            def fake_find_spec(name: str):
                return None if name == "materialyoucolor" else object()

            with (
                mock.patch.object(doctor, "c_config_dir", root / "missing_cfg"),
                mock.patch.object(doctor, "user_config_path", root / "missing_cfg/cli.json"),
                mock.patch.object(doctor, "dots_state_path", root / "missing_state/dots-state.json"),
                mock.patch.object(doctor, "dots_dir", root / "missing_dots"),
                mock.patch.object(doctor, "cli_data_dir", root / "missing_data"),
                mock.patch(
                    "helysium.utils.deps.shutil.which",
                    side_effect=lambda b: "/usr/bin/yay" if b == "yay" else None,
                ),
                mock.patch(
                    "helysium.subcommands.doctor.shutil.which",
                    side_effect=lambda b: f"/usr/bin/{b}" if b in ("pacman", "yay") else None,
                ),
                mock.patch("helysium.subcommands.doctor.importlib.util.find_spec", side_effect=fake_find_spec),
                contextlib.redirect_stdout(stdout),
            ):
                with self.assertRaises(SystemExit) as ctx:
                    doctor.Command(Namespace()).run()
            self.assertEqual(ctx.exception.code, 1)
            out = stdout.getvalue()
            self.assertIn("source: AUR", out)
            self.assertIn("yay -S python-materialyoucolor", out)
            self.assertIn("detected 'yay'", out)


class TestPkgbuildAurReadiness(unittest.TestCase):
    def test_pkgbuild_declares_runtime_aur_dep_and_excludes_aur_helpers_from_depends(self) -> None:
        pkgbuild = (Path(__file__).resolve().parents[1] / "packaging/arch/PKGBUILD").read_text(encoding="utf-8")
        self.assertIn("pkgname=helysium-cli", pkgbuild)
        self.assertIn("license=('GPL-3.0-only')", pkgbuild)
        depends_match = re.search(r"depends=\((.*?)\)", pkgbuild, re.DOTALL)
        self.assertIsNotNone(depends_match)
        depends_block = depends_match.group(1)
        for required_dep in (
            "'python-pillow'",
            "'python-materialyoucolor'",
            "'gpu-screen-recorder'",
            "'slurp'",
            "'grim'",
            "'swappy'",
            "'wl-clipboard'",
            "'cliphist'",
            "'fuzzel'",
            "'libnotify'",
            "'ffmpeg'",
            "'xdg-utils'",
        ):
            self.assertIn(required_dep, depends_block)
        self.assertNotIn("'yay'", depends_block)
        self.assertNotIn("'paru'", depends_block)
        self.assertNotIn("'helysium-shell'", depends_block)
        self.assertIn("completions/_helysium", pkgbuild)
        self.assertIn("LICENSE", pkgbuild)
        self.assertIn("NOTICE", pkgbuild)


if __name__ == "__main__":
    unittest.main()
