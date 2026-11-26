import contextlib
import io
import json
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from helysium import parser
from helysium.subcommands import uninstall
from helysium.utils.dots.manifest import Manifest
from helysium.utils.dots.packages import PackageError
from helysium.utils.dots.state import DotsState

SAMPLE_MANIFEST = """
packages = ["helysium-shell"]

[[components]]
name = "core"
default = true
packages = ["git", "kitty", "shared-tool"]

[[components]]
name = "spotify"
default = false
packages = ["spotify", "spicetify-cli", "shared-tool"]

[[components]]
name = "discord"
default = false
packages = ["equibop-bin", "dart-sass"]
"""


class FakeInstaller:
    def __init__(self, installed: set[str], fail_on: set[str] | None = None) -> None:
        self.installed = set(installed)
        self.fail_on = set(fail_on or set())
        self.removed_calls: list[list[str]] = []

    def is_installed(self, pkg: str) -> bool:
        return pkg in self.installed

    def remove(self, pkgs: list[str]) -> bool:
        self.removed_calls.append(list(pkgs))
        for p in pkgs:
            if p in self.fail_on:
                raise PackageError(f"pacman failed for {p}")
            self.installed.discard(p)
        return True


class TestUninstallCommand(unittest.TestCase):
    def _make_args(self, **overrides) -> Namespace:
        defaults = {
            "component": None,
            "all": False,
            "dry_run": False,
            "aur_helper": None,
            "noconfirm": False,
        }
        defaults.update(overrides)
        return Namespace(**defaults)

    def test_uninstall_help(self) -> None:
        stdout = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["helysium", "uninstall", "--help"]),
            contextlib.redirect_stdout(stdout),
        ):
            with self.assertRaises(SystemExit) as ctx:
                parser.parse_args()
        self.assertEqual(ctx.exception.code, 0)
        out = stdout.getvalue()
        self.assertIn("--component", out)
        self.assertIn("--all", out)
        self.assertIn("--dry-run", out)

    def test_unknown_component_exits_nonzero(self) -> None:
        manifest = Manifest.parse(SAMPLE_MANIFEST)
        state = DotsState(applied_rev="abc1234", enabled_components=["core"], packages={"git": "git"})
        stderr = io.StringIO()
        with (
            mock.patch.object(DotsState, "load", return_value=state),
            mock.patch("helysium.subcommands.uninstall._load_local_manifest", return_value=manifest),
            contextlib.redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                uninstall.Command(self._make_args(component=["nonexistent"])).run()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("unknown component", stderr.getvalue())

    def test_dry_run_makes_no_changes_and_does_not_call_installer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "dots-state.json"
            personal_cfg = Path(tmp) / "spicetify.ini"
            personal_cfg.write_text("user-setting=1\n", encoding="utf-8")
            initial_state = {
                "aur_helper": "paru",
                "applied_rev": "abc1234",
                "enabled_components": ["core", "spotify"],
                "packages": {"spotify": "spotify", "spicetify-cli": "spicetify-cli", "shared-tool": "shared-tool"},
                "local_packages": {},
                "deployed_files": {str(personal_cfg): "spicetify/config"},
            }
            state_file.write_text(json.dumps(initial_state), encoding="utf-8")
            manifest = Manifest.parse(SAMPLE_MANIFEST)
            stdout = io.StringIO()
            with (
                mock.patch("helysium.utils.dots.state.dots_state_path", state_file),
                mock.patch("helysium.subcommands.uninstall._load_local_manifest", return_value=manifest),
                mock.patch("helysium.subcommands.uninstall.PackageInstaller.get", side_effect=AssertionError("must not call installer")),
                contextlib.redirect_stdout(stdout),
            ):
                uninstall.Command(self._make_args(component=["spotify"], dry_run=True)).run()
            self.assertIn("Dry-run complete", stdout.getvalue())
            self.assertEqual(json.loads(state_file.read_text(encoding="utf-8")), initial_state)
            self.assertEqual(personal_cfg.read_text(encoding="utf-8"), "user-setting=1\n")

    def test_confirmation_declined_cancels_cleanly(self) -> None:
        manifest = Manifest.parse(SAMPLE_MANIFEST)
        state = DotsState(
            applied_rev="abc1234",
            enabled_components=["core", "discord"],
            packages={"equibop-bin": "equibop-bin", "dart-sass": "dart-sass"},
        )
        stdout = io.StringIO()
        with (
            mock.patch.object(DotsState, "load", return_value=state),
            mock.patch("helysium.subcommands.uninstall._load_local_manifest", return_value=manifest),
            mock.patch("helysium.subcommands.uninstall.confirm", return_value=False),
            mock.patch("helysium.subcommands.uninstall.PackageInstaller.get", side_effect=AssertionError("must not call installer")),
            contextlib.redirect_stdout(stdout),
        ):
            uninstall.Command(self._make_args(component=["discord"])).run()
        self.assertIn("Uninstall cancelled", stdout.getvalue())

    def test_valid_component_protects_shared_packages_and_personal_configs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "dots-state.json"
            personal_cfg = Path(tmp) / "user-spotify.conf"
            personal_cfg.write_text("keep-me\n", encoding="utf-8")
            state = DotsState(
                applied_rev="abc1234",
                enabled_components=["core", "spotify"],
                packages={
                    "git": "git",
                    "shared-tool": "shared-tool",
                    "spotify": "spotify",
                    "spicetify-cli": "spicetify-cli",
                },
                deployed_files={str(personal_cfg): "spicetify/config"},
            )
            fake_inst = FakeInstaller(installed={"spotify", "spicetify-cli", "shared-tool", "git"})
            manifest = Manifest.parse(SAMPLE_MANIFEST)
            stdout = io.StringIO()
            # First confirm: decline including shared package 'shared-tool'; second confirm: accept removing removable
            with (
                mock.patch("helysium.utils.dots.state.dots_state_path", state_file),
                mock.patch.object(DotsState, "load", return_value=state),
                mock.patch("helysium.subcommands.uninstall._load_local_manifest", return_value=manifest),
                mock.patch("helysium.subcommands.uninstall.confirm", side_effect=[False, True]),
                mock.patch("helysium.subcommands.uninstall.PackageInstaller.get", return_value=fake_inst),
                contextlib.redirect_stdout(stdout),
            ):
                uninstall.Command(self._make_args(component=["spotify"])).run()

            self.assertEqual(fake_inst.removed_calls, [["spotify"], ["spicetify-cli"]])
            self.assertIn("shared-tool", fake_inst.installed)
            self.assertIn("git", fake_inst.installed)
            self.assertEqual(personal_cfg.read_text(encoding="utf-8"), "keep-me\n")
            self.assertNotIn("spotify", state.enabled_components)
            self.assertIn("shared-tool", state.packages)

    def test_absent_package_and_partial_failure_continue_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "dots-state.json"
            state = DotsState(
                applied_rev="abc1234",
                enabled_components=["core", "discord"],
                packages={"equibop-bin": "equibop-bin", "dart-sass": "dart-sass"},
            )
            # equibop-bin is absent, dart-sass fails removal -> should report both and exit 1
            fake_inst = FakeInstaller(installed={"dart-sass"}, fail_on={"dart-sass"})
            manifest = Manifest.parse(SAMPLE_MANIFEST)
            stdout = io.StringIO()
            with (
                mock.patch("helysium.utils.dots.state.dots_state_path", state_file),
                mock.patch.object(DotsState, "load", return_value=state),
                mock.patch("helysium.subcommands.uninstall._load_local_manifest", return_value=manifest),
                mock.patch("helysium.subcommands.uninstall.confirm", return_value=True),
                mock.patch("helysium.subcommands.uninstall.PackageInstaller.get", return_value=fake_inst),
                contextlib.redirect_stdout(stdout),
            ):
                with self.assertRaises(SystemExit) as ctx:
                    uninstall.Command(self._make_args(component=["discord"])).run()
            self.assertEqual(ctx.exception.code, 1)
            out = stdout.getvalue()
            self.assertIn("Package already absent, skipping: equibop-bin", out)
            self.assertIn("Failed to remove package 'dart-sass'", out)
            self.assertNotIn("equibop-bin", state.packages)
            self.assertIn("dart-sass", state.packages)

    def test_all_preserves_shared_system_packages_and_refuses_blind_uninstall_without_state(self) -> None:
        stdout = io.StringIO()
        with (
            mock.patch.object(DotsState, "load", return_value=DotsState()),
            mock.patch("helysium.subcommands.uninstall._load_local_manifest", return_value=None),
            mock.patch("helysium.subcommands.uninstall.PackageInstaller.get", side_effect=AssertionError("must not call installer")),
            contextlib.redirect_stdout(stdout),
        ):
            uninstall.Command(self._make_args(all=True)).run()
        self.assertIn("Refusing blind uninstall", stdout.getvalue())

        # With valid state, --all removes only non-shared tracked packages
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "dots-state.json"
            state = DotsState(
                applied_rev="abc1234",
                enabled_components=["core", "discord"],
                packages={"git": "git", "kitty": "kitty", "helysium-shell": "helysium-shell", "equibop-bin": "equibop-bin"},
            )
            fake_inst = FakeInstaller(installed={"git", "kitty", "helysium-shell", "equibop-bin"})
            stdout2 = io.StringIO()
            with (
                mock.patch("helysium.utils.dots.state.dots_state_path", state_file),
                mock.patch.object(DotsState, "load", return_value=state),
                mock.patch("helysium.subcommands.uninstall._load_local_manifest", return_value=None),
                mock.patch("helysium.subcommands.uninstall.confirm", return_value=True),
                mock.patch("helysium.subcommands.uninstall.PackageInstaller.get", return_value=fake_inst),
                contextlib.redirect_stdout(stdout2),
            ):
                uninstall.Command(self._make_args(all=True)).run()
            self.assertEqual(fake_inst.removed_calls, [["helysium-shell"], ["equibop-bin"]])
            self.assertIn("git", fake_inst.installed)
            self.assertIn("kitty", fake_inst.installed)


if __name__ == "__main__":
    unittest.main()
