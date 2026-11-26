import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from helysium import parser
from helysium.utils import version
from helysium.utils.dots.manifest import Manifest
from helysium.utils.dots.packages import ArchInstaller, PackageError, PackageInstallDeclined
from helysium.utils.dots.source import DotsSource


def _completed(returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=["mock"], returncode=returncode, stdout=stdout, stderr=stderr)


class TestInstallHelpOffline(unittest.TestCase):
    def test_install_help_never_calls_ensure_clone_or_fetch_when_repo_absent(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["helysium", "install", "--help"]),
            mock.patch.object(DotsSource, "exists", return_value=False),
            mock.patch.object(DotsSource, "ensure", side_effect=AssertionError("ensure() must not be called")),
            mock.patch("helysium.utils.dots.source.subprocess.run", side_effect=AssertionError("git must not run")),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                parser.parse_args()
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("usage: helysium install", stdout.getvalue())
        self.assertIn("not yet cloned locally", stdout.getvalue())
        self.assertEqual(stderr.getvalue(), "")

    def test_install_help_reads_local_manifest_without_ensure_when_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "dots"
            (repo_dir / ".git").mkdir(parents=True)
            (repo_dir / "manifest.toml").write_text(
                '[[components]]\nname = "hypr"\ndefault = true\n\n[[components]]\nname = "equibop"\ndefault = false\n',
                encoding="utf-8",
            )
            stdout = io.StringIO()
            with (
                mock.patch.object(sys, "argv", ["helysium", "install", "--help"]),
                mock.patch("helysium.utils.dots.source.dots_dir", repo_dir),
                mock.patch.object(DotsSource, "ensure", side_effect=AssertionError("ensure() must not be called")),
                contextlib.redirect_stdout(stdout),
            ):
                with self.assertRaises(SystemExit) as ctx:
                    parser.parse_args()
            self.assertEqual(ctx.exception.code, 0)
            out = stdout.getvalue()
            self.assertIn("hypr", out)
            self.assertIn("equibop", out)


class TestVersionReliability(unittest.TestCase):
    def _run_print_version(self, shell_side_effect, qs_which, qs_side_effect) -> str:
        stdout = io.StringIO()
        with (
            mock.patch("helysium.utils.version.print_packages", return_value=None),
            mock.patch("helysium.utils.version.print_dots_version"),
            mock.patch("helysium.utils.version.config_dir", Path("/nonexistent/helysium-test-cfg")),
            mock.patch("helysium.utils.version.shutil.which", return_value=qs_which),
            mock.patch("helysium.utils.version.subprocess.run", side_effect=[shell_side_effect, qs_side_effect] if qs_which else [shell_side_effect]),
            contextlib.redirect_stdout(stdout),
        ):
            version.print_version()
        return stdout.getvalue()

    def test_version_success(self) -> None:
        out = self._run_print_version(
            _completed(0, "helysium-shell 0.2.0\n"),
            "/usr/bin/qs",
            _completed(0, "quickshell 0.1.0\n"),
        )
        self.assertIn("helysium-shell 0.2.0", out)
        self.assertIn("quickshell 0.1.0", out)

    def test_version_missing_helper_and_missing_qs(self) -> None:
        out = self._run_print_version(FileNotFoundError("no such file"), None, None)
        self.assertIn("version helper not available", out)
        self.assertIn("not in PATH", out)

    def test_version_nonzero_exit_codes(self) -> None:
        out = self._run_print_version(
            _completed(2, "", "boom"),
            "/usr/bin/qs",
            _completed(127, "", "lib missing"),
        )
        self.assertIn("version helper failed (exit code 2)", out)
        self.assertIn("failed to query version (exit code 127)", out)

    def test_version_permission_error_and_oserror(self) -> None:
        out = self._run_print_version(
            PermissionError("permission denied"),
            "/usr/bin/qs",
            OSError("exec format error"),
        )
        self.assertIn("version helper not executable", out)
        self.assertIn("unavailable", out)

    def test_version_empty_and_invalid_output(self) -> None:
        out = self._run_print_version(
            _completed(0, "   \n"),
            "/usr/bin/qs",
            _completed(0, "bad\x00binary"),
        )
        self.assertIn("Shell: version unknown (invalid or empty output)", out)
        self.assertIn("Quickshell: version unknown (invalid or empty output)", out)


class TestRequiredVsOptionalPackages(unittest.TestCase):
    def test_required_packages_succeed(self) -> None:
        inst = ArchInstaller("paru")
        with mock.patch.object(inst, "install", return_value=["git", "kitty"]) as install_mock:
            summary = inst.install_with_optional(["git", "kitty"], [])
        install_mock.assert_called_once_with(["git", "kitty"], explicit=True)
        self.assertEqual(summary.installed, {"git": "git", "kitty": "kitty"})
        self.assertEqual(summary.required_installed, ["git", "kitty"])
        self.assertEqual(summary.optional_failed, [])

    def test_required_package_failure_blocks_installation(self) -> None:
        inst = ArchInstaller("paru")
        with mock.patch.object(inst, "install", side_effect=PackageError("failed req")):
            with self.assertRaises(PackageError):
                inst.install_with_optional(["git", "broken-req"], ["opt-app"])

    def test_single_optional_package_failure_does_not_abort(self) -> None:
        inst = ArchInstaller("paru")
        stdout = io.StringIO()

        def fake_install(pkgs, explicit=True):
            if pkgs == ["git"]:
                return ["git"]
            raise PackageError("AUR build failed")

        with (
            mock.patch.object(inst, "install", side_effect=fake_install),
            mock.patch.object(inst, "missing_dependencies", return_value=["todoist-appimage"]),
            contextlib.redirect_stdout(stdout),
        ):
            summary = inst.install_with_optional(["git"], ["todoist-appimage"])

        self.assertEqual(summary.installed, {"git": "git"})
        self.assertEqual(summary.optional_installed, [])
        self.assertEqual(summary.optional_failed, ["todoist-appimage"])
        self.assertIn("1 optional failed", stdout.getvalue())

    def test_multiple_optional_packages_one_fails_others_succeed_or_skip(self) -> None:
        inst = ArchInstaller("paru")
        stdout = io.StringIO()

        def fake_missing(deps):
            if deps == ["already-there"]:
                return []
            return list(deps)

        def fake_install(pkgs, explicit=True):
            if pkgs == ["git", "kitty"]:
                return ["git", "kitty"]
            if pkgs == ["broken-aur"]:
                raise PackageError("404 upstream")
            if pkgs == ["declined-aur"]:
                raise PackageInstallDeclined(["declined-aur"])
            return list(pkgs)

        with (
            mock.patch.object(inst, "missing_dependencies", side_effect=fake_missing),
            mock.patch.object(inst, "query", side_effect=lambda p: (p, "1.0")),
            mock.patch.object(inst, "install", side_effect=fake_install),
            contextlib.redirect_stdout(stdout),
        ):
            summary = inst.install_with_optional(
                ["git", "kitty"],
                ["already-there", "broken-aur", "equibop-bin", "declined-aur"],
            )

        self.assertEqual(
            summary.installed,
            {"git": "git", "kitty": "kitty", "already-there": "already-there", "equibop-bin": "equibop-bin"},
        )
        self.assertEqual(summary.required_installed, ["git", "kitty"])
        self.assertEqual(summary.optional_installed, ["equibop-bin"])
        self.assertEqual(summary.optional_skipped, ["already-there", "declined-aur"])
        self.assertEqual(summary.optional_failed, ["broken-aur"])
        out = stdout.getvalue()
        self.assertIn("2 required, 1 optional installed, 2 optional skipped, 1 optional failed", out)
        self.assertIn("Failed optional package(s): broken-aur", out)

    def test_manifest_splits_required_and_optional_packages(self) -> None:
        m = Manifest.parse(
            """
            packages = ["git", "local:pkg/foo"]

            [[components]]
            name = "core"
            default = true
            packages = ["kitty"]

            [[components]]
            name = "discord"
            default = false
            packages = ["equibop-bin", "kitty"]
            """
        )
        m.resolve_components(enable=["discord"])
        self.assertEqual(m.enabled_required_packages(), ["git", "kitty"])
        self.assertEqual(m.enabled_optional_packages(), ["equibop-bin"])


if __name__ == "__main__":
    unittest.main()
