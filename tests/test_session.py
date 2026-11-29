import io
import os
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

from helysium.parser import parse_args  # noqa: E402
from helysium.subcommands import session  # noqa: E402


class TestSessionParser(unittest.TestCase):
    def test_session_lock_and_logout_parse_correctly(self) -> None:
        with mock.patch.object(sys, "argv", ["helysium", "session", "lock"]):
            _, args = parse_args()
        self.assertIs(args.cls, session.Command)
        self.assertEqual(args.session_action, "lock")

        with mock.patch.object(sys, "argv", ["helysium", "session", "logout"]):
            _, args = parse_args()
        self.assertIs(args.cls, session.Command)
        self.assertEqual(args.session_action, "logout")
        self.assertFalse(args.yes)

        for flag in ("-y", "--yes"):
            with mock.patch.object(sys, "argv", ["helysium", "session", "logout", flag]):
                _, args = parse_args()
            self.assertIs(args.cls, session.Command)
            self.assertEqual(args.session_action, "logout")
            self.assertTrue(args.yes)


class TestSessionCommandExecution(unittest.TestCase):
    def test_lock_uses_xdg_session_id_for_graphical_session_without_sudo(self) -> None:
        props_proc = subprocess.CompletedProcess(
            ["/usr/bin/loginctl", "show-session", "42", "--property=Type", "--property=Remote"],
            0,
            "Type=wayland\nRemote=no\n",
            "",
        )
        lock_proc = subprocess.CompletedProcess(["/usr/bin/loginctl", "lock-session", "42"], 0, "", "")
        out = io.StringIO()
        err = io.StringIO()
        with (
            mock.patch.object(session.sys, "platform", "linux"),
            mock.patch.dict(os.environ, {"XDG_SESSION_ID": "42"}, clear=True),
            mock.patch.object(session, "require_binary", return_value="/usr/bin/loginctl"),
            mock.patch.object(session.subprocess, "run", side_effect=[props_proc, lock_proc]) as run_mock,
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            session.Command(Namespace(session_action="lock")).run()

        self.assertEqual(run_mock.call_count, 2)
        lock_cmd = run_mock.call_args_list[1].args[0]
        self.assertEqual(lock_cmd, ["/usr/bin/loginctl", "lock-session", "42"])
        self.assertNotIn("sudo", lock_cmd)
        self.assertNotIn("lock-sessions", lock_cmd)
        self.assertIn("lock requested", out.getvalue().lower())
        self.assertEqual(err.getvalue(), "")

    def test_lock_falls_back_to_loginctl_auto_when_env_missing(self) -> None:
        id_proc = subprocess.CompletedProcess(
            ["/usr/bin/loginctl", "show-session", "auto", "--property=Id", "--value"],
            0,
            "c7\n",
            "",
        )
        props_proc = subprocess.CompletedProcess(
            ["/usr/bin/loginctl", "show-session", "c7", "--property=Type", "--property=Remote"],
            0,
            "Type=x11\nRemote=no\n",
            "",
        )
        lock_proc = subprocess.CompletedProcess(["/usr/bin/loginctl", "lock-session", "c7"], 0, "", "")
        with (
            mock.patch.object(session.sys, "platform", "linux"),
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(session, "require_binary", return_value="/usr/bin/loginctl"),
            mock.patch.object(session.subprocess, "run", side_effect=[id_proc, props_proc, lock_proc]) as run_mock,
            redirect_stdout(io.StringIO()),
        ):
            session.Command(Namespace(session_action="lock")).run()

        self.assertEqual(
            run_mock.call_args_list[0].args[0],
            ["/usr/bin/loginctl", "show-session", "auto", "--property=Id", "--value"],
        )
        self.assertEqual(run_mock.call_args_list[2].args[0], ["/usr/bin/loginctl", "lock-session", "c7"])

    def test_lock_rejects_tty_and_ssh_sessions_without_calling_lock_session(self) -> None:
        for props_stdout, expected_msg in (
            ("Type=tty\nRemote=no\n", "non-graphical"),
            ("Type=wayland\nRemote=yes\n", "remote/ssh"),
        ):
            props_proc = subprocess.CompletedProcess([], 0, props_stdout, "")
            err = io.StringIO()
            with (
                mock.patch.object(session.sys, "platform", "linux"),
                mock.patch.dict(os.environ, {"XDG_SESSION_ID": "9"}, clear=True),
                mock.patch.object(session, "require_binary", return_value="/usr/bin/loginctl"),
                mock.patch.object(session.subprocess, "run", return_value=props_proc) as run_mock,
                redirect_stderr(err),
                self.assertRaises(SystemExit) as ctx,
            ):
                session.Command(Namespace(session_action="lock")).run()
            self.assertEqual(ctx.exception.code, 1)
            self.assertEqual(run_mock.call_count, 1)
            self.assertIn(expected_msg, err.getvalue().lower())

    def test_logout_targets_only_current_session_and_respects_confirmation(self) -> None:
        # Declining confirmation must not call terminate-session
        out_cancel = io.StringIO()
        with (
            mock.patch.object(session.sys, "platform", "linux"),
            mock.patch.dict(os.environ, {"XDG_SESSION_ID": "12"}, clear=True),
            mock.patch.object(session, "require_binary", return_value="/usr/bin/loginctl"),
            mock.patch.object(session, "confirm", return_value=False) as confirm_mock,
            mock.patch.object(session.subprocess, "run") as run_mock,
            redirect_stdout(out_cancel),
        ):
            session.Command(Namespace(session_action="logout", yes=False)).run()
        confirm_mock.assert_called_once()
        run_mock.assert_not_called()
        self.assertIn("cancelled", out_cancel.getvalue().lower())

        # --yes bypasses confirmation and terminates ONLY session 12 (never terminate-user)
        term_proc = subprocess.CompletedProcess(["/usr/bin/loginctl", "terminate-session", "12"], 0, "", "")
        out_ok = io.StringIO()
        with (
            mock.patch.object(session.sys, "platform", "linux"),
            mock.patch.dict(os.environ, {"XDG_SESSION_ID": "12"}, clear=True),
            mock.patch.object(session, "require_binary", return_value="/usr/bin/loginctl"),
            mock.patch.object(session, "confirm") as confirm_mock,
            mock.patch.object(session.subprocess, "run", return_value=term_proc) as run_mock,
            redirect_stdout(out_ok),
        ):
            session.Command(Namespace(session_action="logout", yes=True)).run()
        confirm_mock.assert_not_called()
        cmd = run_mock.call_args.args[0]
        self.assertEqual(cmd, ["/usr/bin/loginctl", "terminate-session", "12"])
        self.assertNotIn("terminate-user", cmd)
        self.assertNotIn("sudo", cmd)
        self.assertIn("terminated", out_ok.getvalue().lower())

    def test_missing_session_refuses_to_lock_or_terminate(self) -> None:
        fail_auto = subprocess.CompletedProcess([], 1, "", "No session 'auto' known")
        for action in ("lock", "logout"):
            err = io.StringIO()
            with (
                mock.patch.object(session.sys, "platform", "linux"),
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch.object(session, "require_binary", return_value="/usr/bin/loginctl"),
                mock.patch.object(session.subprocess, "run", return_value=fail_auto) as run_mock,
                redirect_stderr(err),
                self.assertRaises(SystemExit) as ctx,
            ):
                session.Command(Namespace(session_action=action, yes=True)).run()
            self.assertEqual(ctx.exception.code, 1)
            self.assertEqual(run_mock.call_count, 1)
            self.assertIn("session", err.getvalue().lower())

    def test_missing_loginctl_and_polkit_refusal_handled(self) -> None:
        err_missing = io.StringIO()
        with (
            mock.patch.object(session.sys, "platform", "linux"),
            mock.patch("helysium.utils.deps.shutil.which", return_value=None),
            redirect_stderr(err_missing),
            self.assertRaises(SystemExit) as ctx_missing,
        ):
            session.Command(Namespace(session_action="lock")).run()
        self.assertEqual(ctx_missing.exception.code, 1)
        self.assertIn("loginctl", err_missing.getvalue())

        polkit_fail = subprocess.CompletedProcess([], 1, "", "Access denied")
        err_polkit = io.StringIO()
        with (
            mock.patch.object(session.sys, "platform", "linux"),
            mock.patch.dict(os.environ, {"XDG_SESSION_ID": "3"}, clear=True),
            mock.patch.object(session, "require_binary", return_value="/usr/bin/loginctl"),
            mock.patch.object(session.subprocess, "run", return_value=polkit_fail),
            redirect_stderr(err_polkit),
            self.assertRaises(SystemExit) as ctx_polkit,
        ):
            session.Command(Namespace(session_action="logout", yes=True)).run()
        self.assertEqual(ctx_polkit.exception.code, 1)
        self.assertIn("polkit", err_polkit.getvalue().lower())


if __name__ == "__main__":
    unittest.main()
