import io
import re
import subprocess
import sys
import unittest
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from helysium import _version  # noqa: E402
from helysium.parser import parse_args  # noqa: E402
from helysium.subcommands import power  # noqa: E402


class TestPowerParser(unittest.TestCase):
    def test_all_power_subcommands_parse_correctly(self) -> None:
        for action in ("suspend", "hibernate", "shutdown", "reboot"):
            with mock.patch.object(sys, "argv", ["helysium", "power", action]):
                _, args = parse_args()
            self.assertIs(args.cls, power.Command)
            self.assertEqual(args.power_action, action)
            self.assertFalse(args.yes)

    def test_suspend_then_hibernate_is_rejected_by_parser(self) -> None:
        err = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["helysium", "power", "suspend-then-hibernate"]),
            redirect_stderr(err),
            self.assertRaises(SystemExit) as ctx,
        ):
            parse_args()
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("invalid choice", err.getvalue().lower())

    def test_yes_flags_supported(self) -> None:
        for flag in ("-y", "--yes"):
            with mock.patch.object(sys, "argv", ["helysium", "power", "shutdown", flag]):
                _, args = parse_args()
            self.assertIs(args.cls, power.Command)
            self.assertEqual(args.power_action, "shutdown")
            self.assertTrue(args.yes)


class TestPowerCommandExecution(unittest.TestCase):
    def _run_power(self, action: str, *, yes: bool = False) -> tuple[str, str]:
        out = io.StringIO()
        err = io.StringIO()
        args = Namespace(power_action=action, yes=yes)
        with redirect_stdout(out), redirect_stderr(err):
            power.Command(args).run()
        return out.getvalue(), err.getvalue()

    def test_suspend_runs_directly_without_confirmation_or_sudo(self) -> None:
        completed = subprocess.CompletedProcess(["/usr/bin/systemctl", "suspend"], 0, "", "")
        with (
            mock.patch.object(power.sys, "platform", "linux"),
            mock.patch.object(power, "require_binary", return_value="/usr/bin/systemctl") as req,
            mock.patch.object(power, "confirm") as confirm_mock,
            mock.patch.object(power.subprocess, "run", return_value=completed) as run_mock,
        ):
            out, err = self._run_power("suspend")

        req.assert_called_once_with("systemctl", purpose="suspend the system", package="systemd")
        confirm_mock.assert_not_called()
        run_mock.assert_called_once_with(
            ["/usr/bin/systemctl", "suspend"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotIn("sudo", run_mock.call_args.args[0])
        self.assertIn("completed", out.lower())
        self.assertEqual(err, "")

    def test_sensitive_actions_require_confirmation_and_cancel_safely(self) -> None:
        for action in ("hibernate", "shutdown", "reboot"):
            with (
                mock.patch.object(power.sys, "platform", "linux"),
                mock.patch.object(power, "require_binary", return_value="/usr/bin/systemctl"),
                mock.patch.object(power, "confirm", return_value=False) as confirm_mock,
                mock.patch.object(power.subprocess, "run") as run_mock,
            ):
                out, err = self._run_power(action, yes=False)

            confirm_mock.assert_called_once()
            run_mock.assert_not_called()
            self.assertIn("cancelled", out.lower())
            self.assertEqual(err, "")

    def test_sensitive_actions_execute_when_confirmed_or_with_yes_flag(self) -> None:
        expected_verbs = {
            "hibernate": "hibernate",
            "shutdown": "poweroff",
            "reboot": "reboot",
        }
        for action, verb in expected_verbs.items():
            completed = subprocess.CompletedProcess(["/usr/bin/systemctl", verb], 0, "", "")

            # Interactive confirmation accepted
            with (
                mock.patch.object(power.sys, "platform", "linux"),
                mock.patch.object(power, "require_binary", return_value="/usr/bin/systemctl"),
                mock.patch.object(power, "confirm", return_value=True) as confirm_mock,
                mock.patch.object(power.subprocess, "run", return_value=completed) as run_mock,
            ):
                out, _ = self._run_power(action, yes=False)
            confirm_mock.assert_called_once()
            run_mock.assert_called_once_with(
                ["/usr/bin/systemctl", verb],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotIn("sudo", run_mock.call_args.args[0])
            self.assertIn("completed", out.lower())

            # --yes flag skips confirmation
            with (
                mock.patch.object(power.sys, "platform", "linux"),
                mock.patch.object(power, "require_binary", return_value="/usr/bin/systemctl"),
                mock.patch.object(power, "confirm") as confirm_mock,
                mock.patch.object(power.subprocess, "run", return_value=completed) as run_mock,
            ):
                out, _ = self._run_power(action, yes=True)
            confirm_mock.assert_not_called()
            run_mock.assert_called_once_with(
                ["/usr/bin/systemctl", verb],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotIn("sudo", run_mock.call_args.args[0])
            self.assertIn("completed", out.lower())

    def test_missing_systemctl_exits_with_clear_diagnostic(self) -> None:
        err = io.StringIO()
        with (
            mock.patch.object(power.sys, "platform", "linux"),
            mock.patch("helysium.utils.deps.shutil.which", return_value=None),
            redirect_stderr(err),
            self.assertRaises(SystemExit) as ctx,
        ):
            power.Command(Namespace(power_action="suspend", yes=False)).run()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("systemctl", err.getvalue())
        self.assertIn("systemd", err.getvalue())

    def test_polkit_refusal_reports_clear_error_without_claiming_success(self) -> None:
        failed = subprocess.CompletedProcess(
            ["/usr/bin/systemctl", "poweroff"],
            1,
            "",
            "Failed to power off system via logind: Interactive authentication required.",
        )
        out = io.StringIO()
        err = io.StringIO()
        with (
            mock.patch.object(power.sys, "platform", "linux"),
            mock.patch.object(power, "require_binary", return_value="/usr/bin/systemctl"),
            mock.patch.object(power.subprocess, "run", return_value=failed),
            redirect_stdout(out),
            redirect_stderr(err),
            self.assertRaises(SystemExit) as ctx,
        ):
            power.Command(Namespace(power_action="shutdown", yes=True)).run()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("polkit", err.getvalue().lower())
        self.assertNotIn("completed", out.getvalue().lower())

    def test_hibernation_unavailable_reports_clear_error(self) -> None:
        failed = subprocess.CompletedProcess(
            ["/usr/bin/systemctl", "hibernate"],
            1,
            "",
            "Call to Hibernate failed: Not enough swap space for hibernation",
        )
        err = io.StringIO()
        with (
            mock.patch.object(power.sys, "platform", "linux"),
            mock.patch.object(power, "require_binary", return_value="/usr/bin/systemctl"),
            mock.patch.object(power.subprocess, "run", return_value=failed),
            redirect_stderr(err),
            self.assertRaises(SystemExit) as ctx,
        ):
            power.Command(Namespace(power_action="hibernate", yes=True)).run()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("hibernation is unavailable", err.getvalue().lower())

    def test_non_systemd_and_non_linux_environments_rejected(self) -> None:
        err_os = io.StringIO()
        with (
            mock.patch.object(power.sys, "platform", "darwin"),
            redirect_stderr(err_os),
            self.assertRaises(SystemExit) as ctx_os,
        ):
            power.Command(Namespace(power_action="suspend", yes=False)).run()
        self.assertEqual(ctx_os.exception.code, 1)
        self.assertIn("linux", err_os.getvalue().lower())

        failed_bus = subprocess.CompletedProcess(
            ["/usr/bin/systemctl", "reboot"],
            1,
            "",
            "System has not been booted with systemd as init system (PID 1).",
        )
        err_bus = io.StringIO()
        with (
            mock.patch.object(power.sys, "platform", "linux"),
            mock.patch.object(power, "require_binary", return_value="/usr/bin/systemctl"),
            mock.patch.object(power.subprocess, "run", return_value=failed_bus),
            redirect_stderr(err_bus),
            self.assertRaises(SystemExit) as ctx_bus,
        ):
            power.Command(Namespace(power_action="reboot", yes=True)).run()
        self.assertEqual(ctx_bus.exception.code, 1)
        self.assertIn("incompatible system environment", err_bus.getvalue().lower())

    def test_process_launch_oserror_and_generic_nonzero_handled(self) -> None:
        err_os = io.StringIO()
        with (
            mock.patch.object(power.sys, "platform", "linux"),
            mock.patch.object(power, "require_binary", return_value="/usr/bin/systemctl"),
            mock.patch.object(power.subprocess, "run", side_effect=OSError("exec format error")),
            redirect_stderr(err_os),
            self.assertRaises(SystemExit) as ctx_os,
        ):
            power.Command(Namespace(power_action="suspend", yes=False)).run()
        self.assertEqual(ctx_os.exception.code, 1)
        self.assertIn("failed to launch systemctl", err_os.getvalue().lower())

        failed_gen = subprocess.CompletedProcess(["/usr/bin/systemctl", "suspend"], 2, "", "unexpected failure")
        err_gen = io.StringIO()
        with (
            mock.patch.object(power.sys, "platform", "linux"),
            mock.patch.object(power, "require_binary", return_value="/usr/bin/systemctl"),
            mock.patch.object(power.subprocess, "run", return_value=failed_gen),
            redirect_stderr(err_gen),
            self.assertRaises(SystemExit) as ctx_gen,
        ):
            power.Command(Namespace(power_action="suspend", yes=False)).run()
        self.assertEqual(ctx_gen.exception.code, 1)
        self.assertIn("exit code 2", err_gen.getvalue().lower())

    def test_cli_version_bumped_to_0_1_5(self) -> None:
        self.assertEqual(_version.__version__, "0.1.5")
        pkgbuild = (REPO_ROOT / "packaging" / "arch" / "PKGBUILD").read_text(encoding="utf-8")
        self.assertRegex(pkgbuild, re.compile(r"^pkgver=0\.1\.5$", re.M))
        self.assertRegex(pkgbuild, re.compile(r"^pkgrel=1$", re.M))


if __name__ == "__main__":
    unittest.main()
