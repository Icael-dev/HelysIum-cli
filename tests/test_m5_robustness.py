import contextlib
import io
import os
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import helysium
from helysium.subcommands import resizer, toggle, update
from helysium.utils import hypr
from helysium.utils.dots.packages import ArchInstaller, PackageError, PackageInstallDeclined


class TestCentralizedHyprlandIPC(unittest.TestCase):
    def _run_main(self, argv: list[str], env_override: dict[str, str] | None = None) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        env = env_override or {}
        rc = 0
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(sys, "argv", ["helysium", *argv]),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            try:
                helysium.main()
            except SystemExit as exc:
                rc = exc.code if isinstance(exc.code, int) else 1
        return rc, stdout.getvalue(), stderr.getvalue()

    def test_toggle_hyprland_unavailable_exits_cleanly_without_traceback(self) -> None:
        rc, _, stderr = self._run_main(
            ["toggle", "specialws"],
            {"XDG_RUNTIME_DIR": "", "HYPRLAND_INSTANCE_SIGNATURE": ""},
        )
        self.assertEqual(rc, 1)
        self.assertIn("Fatal:", stderr)
        self.assertIn("Hyprland session not detected", stderr)
        self.assertNotIn("Traceback", stderr)

    def test_toggle_normal_operation_succeeds(self) -> None:
        with (
            mock.patch("helysium.subcommands.toggle.hypr.message", return_value=[{"focused": True, "specialWorkspace": {"name": "special:music"}}]),
            mock.patch("helysium.subcommands.toggle.hypr.dispatch", return_value=True) as dispatch_mock,
        ):
            rc, _, stderr = self._run_main(["toggle", "specialws"])
        self.assertEqual(rc, 0)
        self.assertEqual(stderr, "")
        dispatch_mock.assert_called_once_with("togglespecialworkspace", "music")

    def test_wallpaper_random_hyprland_ipc_error_exits_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "wall.png").write_bytes(b"fake")
            rc, _, stderr = self._run_main(
                ["wallpaper", "-r", tmp],
                {"XDG_RUNTIME_DIR": tmp, "HYPRLAND_INSTANCE_SIGNATURE": "missing-sig"},
            )
        self.assertEqual(rc, 1)
        self.assertIn("Fatal:", stderr)
        self.assertIn("Hyprland IPC socket", stderr)
        self.assertNotIn("Traceback", stderr)

    def test_wallpaper_random_normal_operation_succeeds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wall = Path(tmp) / "wall.png"
            wall.write_bytes(b"fake")
            with (
                mock.patch("helysium.utils.wallpaper.message", return_value=[{"width": 1920, "height": 1080}]),
                mock.patch("helysium.utils.wallpaper.check_wall", return_value=True),
                mock.patch("helysium.utils.wallpaper.set_wallpaper") as set_mock,
            ):
                rc, _, stderr = self._run_main(["wallpaper", "-r", tmp])
        self.assertEqual(rc, 0)
        self.assertEqual(stderr, "")
        set_mock.assert_called_once_with(wall, False)

    def test_resizer_pip_hyprland_ipc_error_exits_nonzero(self) -> None:
        rc, _, stderr = self._run_main(
            ["resizer", "pip"],
            {"XDG_RUNTIME_DIR": "", "HYPRLAND_INSTANCE_SIGNATURE": ""},
        )
        self.assertEqual(rc, 1)
        self.assertIn("Fatal:", stderr)
        self.assertIn("Hyprland session not detected", stderr)
        self.assertNotIn("Traceback", stderr)

    def test_resizer_active_mode_hyprland_ipc_error_exits_nonzero(self) -> None:
        rc, _, stderr = self._run_main(
            ["resizer", "active", "titleContains", "500", "500", "float"],
            {"XDG_RUNTIME_DIR": "", "HYPRLAND_INSTANCE_SIGNATURE": ""},
        )
        self.assertEqual(rc, 1)
        self.assertIn("Fatal:", stderr)
        self.assertIn("Hyprland", stderr)

    def test_resizer_daemon_missing_socket2_exits_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rc, _, stderr = self._run_main(
                ["resizer", "--daemon"],
                {"XDG_RUNTIME_DIR": tmp, "HYPRLAND_INSTANCE_SIGNATURE": "missing-sig"},
            )
        self.assertEqual(rc, 1)
        self.assertIn("Fatal:", stderr)
        self.assertIn("Hyprland event socket not found", stderr)
        self.assertNotIn("Traceback", stderr)

    def test_resizer_pip_normal_operation_succeeds(self) -> None:
        with (
            mock.patch(
                "helysium.subcommands.resizer.hypr.message",
                return_value={"address": "0x1234", "title": "PiP", "floating": True},
            ),
            mock.patch.object(resizer.Command, "_apply_pip_action") as pip_mock,
        ):
            rc, _, stderr = self._run_main(["resizer", "pip"])
        self.assertEqual(rc, 0)
        self.assertEqual(stderr, "")
        pip_mock.assert_called_once_with("1234")

    def test_main_does_not_mask_unexpected_programming_errors(self) -> None:
        with (
            mock.patch.object(sys, "argv", ["helysium", "toggle", "specialws"]),
            mock.patch.object(toggle.Command, "run", side_effect=KeyError("unexpected bug")),
        ):
            with self.assertRaises(KeyError):
                helysium.main()


class TestUpdateSyncPackagesOptionalIsolation(unittest.TestCase):
    def _cmd(self) -> update.Command:
        return update.Command(Namespace(noconfirm=False, aur_helper=None, packages=True, no_packages=False, no_hooks=False))

    def test_no_new_packages_does_not_invoke_installer(self) -> None:
        cmd = self._cmd()
        inst = ArchInstaller("paru")
        current = {"git": "git", "kitty": "kitty"}
        with (
            mock.patch.object(inst, "install") as install_mock,
            mock.patch.object(inst, "install_with_optional") as opt_mock,
        ):
            result = cmd.sync_packages(inst, current, ["git", "kitty"], required=["git", "kitty"], optional=[])
        install_mock.assert_not_called()
        opt_mock.assert_not_called()
        self.assertEqual(result, current)

    def test_required_packages_only_uses_blocking_install(self) -> None:
        cmd = self._cmd()
        inst = ArchInstaller("paru")
        with mock.patch.object(inst, "install", return_value=["ripgrep"]) as install_mock:
            result = cmd.sync_packages(
                inst,
                {"git": "git"},
                ["git", "ripgrep"],
                required=["git", "ripgrep"],
                optional=[],
            )
        install_mock.assert_called_once_with(["ripgrep"])
        self.assertEqual(result, {"git": "git", "ripgrep": "ripgrep"})

    def test_required_package_failure_blocks_update(self) -> None:
        cmd = self._cmd()
        inst = ArchInstaller("paru")
        with mock.patch.object(inst, "install", side_effect=PackageError("req broken")):
            with self.assertRaises(PackageError):
                cmd.sync_packages(
                    inst,
                    {"git": "git"},
                    ["git", "new-req", "opt-aur"],
                    required=["git", "new-req"],
                    optional=["opt-aur"],
                )

    def test_single_optional_aur_failure_does_not_abort_and_is_not_recorded(self) -> None:
        cmd = self._cmd()
        inst = ArchInstaller("paru")
        stdout = io.StringIO()
        with (
            mock.patch.object(inst, "missing_dependencies", return_value=["todoist-appimage"]),
            mock.patch.object(inst, "install", side_effect=PackageError("AUR failed")),
            contextlib.redirect_stdout(stdout),
        ):
            result = cmd.sync_packages(
                inst,
                {"git": "git"},
                ["git", "todoist-appimage"],
                required=["git"],
                optional=["todoist-appimage"],
            )
        self.assertEqual(result, {"git": "git"})
        self.assertIn("0 required, 0 optional installed, 0 optional skipped, 1 optional failed", stdout.getvalue())
        self.assertIn("Failed optional package(s): todoist-appimage", stdout.getvalue())

    def test_multiple_optional_packages_one_fails_others_continue_with_exact_summary(self) -> None:
        cmd = self._cmd()
        inst = ArchInstaller("paru")
        stdout = io.StringIO()

        def fake_missing(deps):
            return [] if deps == ["already-opt"] else list(deps)

        def fake_install(pkgs, explicit=True):
            if pkgs == ["new-req"]:
                return ["new-req"]
            if pkgs == ["broken-aur"]:
                raise PackageError("checksum error")
            if pkgs == ["declined-opt"]:
                raise PackageInstallDeclined(["declined-opt"])
            return list(pkgs)

        with (
            mock.patch.object(inst, "missing_dependencies", side_effect=fake_missing),
            mock.patch.object(inst, "query", side_effect=lambda p: (p, "1.0")),
            mock.patch.object(inst, "install", side_effect=fake_install),
            contextlib.redirect_stdout(stdout),
        ):
            result = cmd.sync_packages(
                inst,
                {"git": "git"},
                ["git", "new-req", "already-opt", "broken-aur", "equibop-bin", "declined-opt"],
                required=["git", "new-req"],
                optional=["already-opt", "broken-aur", "equibop-bin", "declined-opt"],
            )

        # Already-tracked 'git' preserved, 'new-req' + 'already-opt' + 'equibop-bin' recorded,
        # 'broken-aur' and 'declined-opt' NOT falsely recorded.
        self.assertEqual(
            result,
            {"git": "git", "new-req": "new-req", "already-opt": "already-opt", "equibop-bin": "equibop-bin"},
        )
        out = stdout.getvalue()
        self.assertIn("1 required, 1 optional installed, 2 optional skipped, 1 optional failed", out)
        self.assertIn("Failed optional package(s): broken-aur", out)


if __name__ == "__main__":
    unittest.main()
