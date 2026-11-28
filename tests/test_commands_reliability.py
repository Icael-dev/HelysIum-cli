import contextlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from helysium.subcommands import clipboard, emoji, record, screenshot, shell
from helysium.utils import deps, hypr, notify, theme


def _completed(returncode: int = 0, stdout: str | bytes = "", stderr: str | bytes = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=["mock"], returncode=returncode, stdout=stdout, stderr=stderr)


class TestDepsHelper(unittest.TestCase):
    def test_require_binary_missing_exits_with_package_hint(self) -> None:
        stderr = io.StringIO()
        with mock.patch("helysium.utils.deps.shutil.which", return_value=None):
            with contextlib.redirect_stderr(stderr):
                with self.assertRaises(SystemExit) as ctx:
                    deps.require_binary("fuzzel", purpose="pick an item")
        self.assertEqual(ctx.exception.code, 1)
        out = stderr.getvalue()
        self.assertIn("fuzzel", out)
        self.assertIn("install Arch package 'fuzzel'", out)

    def test_check_optional_binary_missing_warns_to_stderr_and_returns_none(self) -> None:
        stderr = io.StringIO()
        with mock.patch("helysium.utils.deps.shutil.which", return_value=None):
            with contextlib.redirect_stderr(stderr):
                res = deps.check_optional_binary("sass", purpose="Discord theme compilation")
        self.assertIsNone(res)
        out = stderr.getvalue()
        self.assertIn("sass", out)
        self.assertIn("dart-sass", out)


class TestThemeHooksReliability(unittest.TestCase):
    def test_dconf_write_missing_binary_warns_without_raising(self) -> None:
        stderr = io.StringIO()
        with (
            mock.patch("helysium.utils.deps.shutil.which", return_value=None),
            mock.patch("helysium.utils.theme.subprocess.run") as run_mock,
            contextlib.redirect_stderr(stderr),
        ):
            theme._dconf_write("/org/gnome/desktop/interface/color-scheme", "prefer-dark")
        run_mock.assert_not_called()
        self.assertIn("dconf", stderr.getvalue())

    def test_dconf_write_still_validates_value_even_if_dconf_missing(self) -> None:
        with mock.patch("helysium.utils.deps.shutil.which", return_value=None):
            with self.assertRaises(ValueError):
                theme._dconf_write("/org/gnome/desktop/interface/color-scheme", "bad\x00value")

    def test_apply_discord_no_clients_skips_sass_and_creates_no_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp)
            stderr = io.StringIO()
            with (
                mock.patch.object(theme, "config_dir", cfg_dir),
                mock.patch("helysium.utils.theme.subprocess.check_output") as check_out_mock,
                contextlib.redirect_stderr(stderr),
            ):
                theme.apply_discord("$primary: #112233;\n")
            check_out_mock.assert_not_called()
            self.assertEqual(list(cfg_dir.iterdir()), [])
            self.assertEqual(stderr.getvalue(), "")

    def test_apply_discord_client_present_sass_missing_warns_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp)
            (cfg_dir / "equibop").mkdir()
            stderr = io.StringIO()
            with (
                mock.patch.object(theme, "config_dir", cfg_dir),
                mock.patch("helysium.utils.deps.shutil.which", return_value=None),
                mock.patch("helysium.utils.theme.subprocess.check_output") as check_out_mock,
                contextlib.redirect_stderr(stderr),
            ):
                theme.apply_discord("$primary: #112233;\n")
            check_out_mock.assert_not_called()
            self.assertFalse((cfg_dir / "equibop/themes/helysium.theme.css").exists())
            out = stderr.getvalue()
            self.assertIn("sass", out)
            self.assertIn("dart-sass", out)

    def test_apply_discord_client_present_sass_available_writes_only_existing_clients(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp)
            (cfg_dir / "equibop").mkdir()
            (cfg_dir / "vesktop").mkdir()
            with (
                mock.patch.object(theme, "config_dir", cfg_dir),
                mock.patch("helysium.utils.deps.shutil.which", return_value="/usr/bin/sass"),
                mock.patch("helysium.utils.theme.subprocess.check_output", return_value="/* compiled css */\n") as sass_mock,
            ):
                theme.apply_discord("$primary: #112233;\n")
            sass_mock.assert_called_once()
            self.assertEqual((cfg_dir / "equibop/themes/helysium.theme.css").read_text(), "/* compiled css */\n")
            self.assertEqual((cfg_dir / "vesktop/themes/helysium.theme.css").read_text(), "/* compiled css */\n")
            self.assertFalse((cfg_dir / "Equicord").exists())
            self.assertFalse((cfg_dir / "Vencord").exists())

    def test_apply_btop_htop_cava_killall_missing_writes_theme_and_warns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp)
            tpl_dir = Path(tmp) / "tpl"
            tpl_dir.mkdir()
            (tpl_dir / "btop.theme").write_text("color={{ $primary }}\n")
            (tpl_dir / "htop.theme").write_text("color={{ $primary }}\n")
            (tpl_dir / "cava.conf").write_text("color={{ $primary }}\n")
            colours = {"primary": "112233"}
            stderr = io.StringIO()
            with (
                mock.patch.object(theme, "config_dir", cfg_dir),
                mock.patch.object(theme, "templates_dir", tpl_dir),
                mock.patch("helysium.utils.deps.shutil.which", return_value=None),
                mock.patch("helysium.utils.theme.subprocess.run") as run_mock,
                contextlib.redirect_stderr(stderr),
            ):
                theme.apply_btop(colours)
                theme.apply_htop(colours)
                theme.apply_cava(colours)
            run_mock.assert_not_called()
            self.assertTrue((cfg_dir / "btop/themes/helysium.theme").is_file())
            self.assertTrue((cfg_dir / "htop/htoprc").is_file())
            self.assertTrue((cfg_dir / "cava/config").is_file())
            self.assertIn("killall", stderr.getvalue())
            self.assertIn("psmisc", stderr.getvalue())


class TestClipboardReliability(unittest.TestCase):
    def test_missing_cliphist_exits_cleanly(self) -> None:
        stderr = io.StringIO()
        cmd = clipboard.Command(Namespace(delete=False))
        with (
            mock.patch("helysium.utils.deps.shutil.which", return_value=None),
            contextlib.redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                cmd.run()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("cliphist", stderr.getvalue())

    def test_fuzzel_cancel_returns_cleanly(self) -> None:
        cmd = clipboard.Command(Namespace(delete=False))
        with (
            mock.patch("helysium.utils.deps.shutil.which", return_value="/usr/bin/fake"),
            mock.patch(
                "helysium.subcommands.clipboard.subprocess.run",
                side_effect=[
                    _completed(0, b"1\thello\n", b""),
                    _completed(1, b"", b""),
                ],
            ) as run_mock,
        ):
            cmd.run()
        self.assertEqual(run_mock.call_count, 2)

    def test_fuzzel_real_error_exits_nonzero(self) -> None:
        stderr = io.StringIO()
        cmd = clipboard.Command(Namespace(delete=False))
        with (
            mock.patch("helysium.utils.deps.shutil.which", return_value="/usr/bin/fake"),
            mock.patch(
                "helysium.subcommands.clipboard.subprocess.run",
                side_effect=[
                    _completed(0, b"1\thello\n", b""),
                    _completed(2, b"", b"display error"),
                ],
            ),
            contextlib.redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                cmd.run()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("fuzzel failed", stderr.getvalue())


class TestEmojiReliability(unittest.TestCase):
    def test_missing_fuzzel_exits_cleanly(self) -> None:
        stderr = io.StringIO()
        cmd = emoji.Command(Namespace(picker=True, fetch=False))
        with (
            mock.patch("helysium.utils.deps.shutil.which", return_value=None),
            contextlib.redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                cmd.run()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("fuzzel", stderr.getvalue())

    def test_fuzzel_cancel_and_empty_selection_return_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pkg_dir = Path(tmp) / "pkg"
            pkg_dir.mkdir()
            (pkg_dir / "emojis.txt").write_text("😀 grinning face\n", encoding="utf-8")
            user_data = Path(tmp) / "xdg_data"
            cmd = emoji.Command(Namespace(picker=True, fetch=False))
            for proc_res in (_completed(1, "", ""), _completed(0, "   \n", "")):
                with (
                    mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(user_data)}),
                    mock.patch.object(emoji, "cli_data_dir", pkg_dir),
                    mock.patch("helysium.utils.deps.shutil.which", return_value="/usr/bin/fake"),
                    mock.patch("helysium.subcommands.emoji.subprocess.run", return_value=proc_res) as run_mock,
                ):
                    cmd.run()
                self.assertEqual(run_mock.call_count, 1)

    def test_fetch_writes_to_xdg_data_home_when_package_dir_readonly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ro_pkg_dir = Path(tmp) / "site-packages-data"
            ro_pkg_dir.mkdir()
            packaged_file = ro_pkg_dir / "emojis.txt"
            packaged_file.write_text("📦 packaged fallback\n", encoding="utf-8")
            os.chmod(packaged_file, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
            os.chmod(ro_pkg_dir, stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP)

            user_xdg = Path(tmp) / "xdg_data"
            fake_emojis_json = json.dumps([{"unicode": "🚀", "label": "rocket", "tags": ["space"]}]).encode()
            fake_glyphs_json = json.dumps({"METADATA": {}, "linux": {"char": ""}}).encode()

            try:
                cmd = emoji.Command(Namespace(picker=False, fetch=True))
                with (
                    mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(user_xdg)}),
                    mock.patch.object(emoji, "cli_data_dir", ro_pkg_dir),
                    mock.patch(
                        "helysium.subcommands.emoji.urlopen",
                        side_effect=[io.BytesIO(fake_emojis_json), io.BytesIO(fake_glyphs_json)],
                    ),
                ):
                    # Before fetch, read_emojis falls back to packaged file
                    self.assertIn("packaged fallback", cmd.read_emojis())
                    cmd.run()
                    # After fetch, user file exists and takes precedence
                    user_file = user_xdg / "helysium" / "emojis.txt"
                    self.assertTrue(user_file.is_file())
                    content = user_file.read_text(encoding="utf-8")
                    self.assertIn("🚀 rocket space", content)
                    self.assertIn("nf-linux", content)
                    self.assertIn("🚀 rocket space", cmd.read_emojis())
            finally:
                os.chmod(ro_pkg_dir, stat.S_IRWXU)
                os.chmod(packaged_file, stat.S_IRUSR | stat.S_IWUSR)


class TestHyprAndCaptureReliability(unittest.TestCase):
    def test_hypr_missing_env_raises_ipc_error(self) -> None:
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": "", "HYPRLAND_INSTANCE_SIGNATURE": ""}):
            with self.assertRaises(hypr.HyprlandIPCError):
                hypr.message("monitors")

    def test_hypr_missing_socket_raises_ipc_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": tmp, "HYPRLAND_INSTANCE_SIGNATURE": "nonexistent"}):
                with self.assertRaises(hypr.HyprlandIPCError):
                    hypr.message("monitors")

    def test_screenshot_fullscreen_missing_hypr_socket_exits_cleanly(self) -> None:
        stderr = io.StringIO()
        cmd = screenshot.Command(Namespace(region=None, freeze=False))
        with (
            mock.patch("helysium.utils.deps.shutil.which", return_value="/usr/bin/fake"),
            mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": "", "HYPRLAND_INSTANCE_SIGNATURE": ""}),
            contextlib.redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                cmd.run()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("Hyprland", stderr.getvalue())

    def test_screenshot_fullscreen_no_focused_monitor_falls_back_without_stopiteration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "cache"
            stderr = io.StringIO()
            cmd = screenshot.Command(Namespace(region=None, freeze=False))
            with (
                mock.patch("helysium.utils.deps.shutil.which", return_value="/usr/bin/fake"),
                mock.patch("helysium.subcommands.screenshot.hypr.message", return_value=[{"name": "DP-1", "focused": False}]),
                mock.patch("helysium.subcommands.screenshot.subprocess.check_output", return_value=b"PNG") as grim_mock,
                mock.patch("helysium.subcommands.screenshot.subprocess.run", return_value=_completed(0)),
                mock.patch("helysium.subcommands.screenshot.notify", return_value=""),
                mock.patch.object(screenshot, "screenshots_cache_dir", cache_dir),
                contextlib.redirect_stderr(stderr),
            ):
                cmd.run()
            grim_mock.assert_called_once_with(["grim", "-"])
            self.assertIn("no focused Hyprland monitor", stderr.getvalue())

    def test_screenshot_missing_grim_exits_cleanly(self) -> None:
        stderr = io.StringIO()
        cmd = screenshot.Command(Namespace(region="0,0 100x100", freeze=False))
        with (
            mock.patch("helysium.utils.deps.shutil.which", return_value=None),
            contextlib.redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                cmd.run()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("grim", stderr.getvalue())

    @contextlib.contextmanager
    def _isolated_record_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            with (
                mock.patch("helysium.subcommands.record.recording_state_dir", tmp_path),
                mock.patch("helysium.subcommands.record.recording_session_path", tmp_path / "session.json"),
                mock.patch("helysium.subcommands.record.recording_lock_path", tmp_path / "record.lock"),
                mock.patch("helysium.subcommands.record.recording_last_error_path", tmp_path / "last_error.json"),
            ):
                yield tmp_path

    def test_record_missing_recorder_binary_exits_cleanly(self) -> None:
        stderr = io.StringIO()
        cmd = record.Command(Namespace(pause=False, region=None, sound=False, clipboard=False))
        with (
            self._isolated_record_state(),
            mock.patch("helysium.subcommands.record.shutil.which", return_value=None),
            mock.patch("helysium.utils.deps.shutil.which", return_value=None),
            contextlib.redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                cmd.run()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("gpu-screen-recorder", stderr.getvalue())

    def test_record_slurp_cancel_returns_cleanly(self) -> None:
        cmd = record.Command(Namespace(pause=False, region="slurp", sound=False, clipboard=False))
        with (
            self._isolated_record_state(),
            mock.patch("helysium.utils.deps.shutil.which", return_value="/usr/bin/fake"),
            mock.patch("helysium.subcommands.record.hypr.message", return_value=[]),
            mock.patch("helysium.subcommands.record.subprocess.run", return_value=_completed(1, "", "")),
            mock.patch("helysium.subcommands.record.subprocess.Popen") as popen_mock,
        ):
            cmd.start()
        popen_mock.assert_not_called()

    def test_record_slurp_real_error_exits_nonzero(self) -> None:
        stderr = io.StringIO()
        cmd = record.Command(Namespace(pause=False, region="slurp", sound=False, clipboard=False))
        with (
            self._isolated_record_state(),
            mock.patch("helysium.utils.deps.shutil.which", return_value="/usr/bin/fake"),
            mock.patch("helysium.subcommands.record.hypr.message", return_value=[]),
            mock.patch("helysium.subcommands.record.subprocess.run", return_value=_completed(2, "", "compositor error")),
            contextlib.redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                cmd.start()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("slurp failed", stderr.getvalue())

    def test_record_no_focused_monitor_exits_cleanly(self) -> None:
        stderr = io.StringIO()
        cmd = record.Command(Namespace(pause=False, region=None, sound=False, clipboard=False))
        with (
            self._isolated_record_state(),
            mock.patch("helysium.utils.deps.shutil.which", return_value="/usr/bin/fake"),
            mock.patch("helysium.subcommands.record.hypr.message", return_value=[{"name": "DP-1", "focused": False}]),
            contextlib.redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                cmd.start()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("no focused Hyprland monitor", stderr.getvalue())

    def test_record_missing_hypr_socket_exits_cleanly(self) -> None:
        stderr = io.StringIO()
        cmd = record.Command(Namespace(pause=False, region=None, sound=False, clipboard=False))
        with (
            self._isolated_record_state(),
            mock.patch("helysium.utils.deps.shutil.which", return_value="/usr/bin/fake"),
            mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": "", "HYPRLAND_INSTANCE_SIGNATURE": ""}),
            contextlib.redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                cmd.start()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("Hyprland", stderr.getvalue())


class TestShellAndNotifyReliability(unittest.TestCase):
    def test_shell_missing_qs_exits_cleanly(self) -> None:
        stderr = io.StringIO()
        cmd = shell.Command(Namespace(show=True, log=False, kill=False, restart=False, message=None, daemon=False, log_rules=None))
        with (
            mock.patch("helysium.utils.deps.shutil.which", return_value=None),
            contextlib.redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                cmd.run()
        self.assertEqual(ctx.exception.code, 1)
        out = stderr.getvalue()
        self.assertIn("qs", out)
        self.assertIn("quickshell-git", out)

    def test_shell_daemon_success_returns_cleanly(self) -> None:
        cmd = shell.Command(Namespace(show=False, log=False, kill=False, restart=False, message=None, daemon=True, log_rules=None))
        with (
            mock.patch("helysium.utils.deps.shutil.which", return_value="/usr/bin/qs"),
            mock.patch("helysium.subcommands.shell.subprocess.run", return_value=_completed(0)) as run_mock,
        ):
            cmd.run()
        run_mock.assert_called_once_with(["qs", "-c", "helysium", "-n", "-d"], check=False)

    def test_shell_daemon_nonzero_exit_propagates_failure(self) -> None:
        stderr = io.StringIO()
        cmd = shell.Command(Namespace(show=False, log=False, kill=False, restart=False, message=None, daemon=True, log_rules=None))
        with (
            mock.patch("helysium.utils.deps.shutil.which", return_value="/usr/bin/qs"),
            mock.patch("helysium.subcommands.shell.subprocess.run", return_value=_completed(2)),
            contextlib.redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                cmd.run()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("exit code 2", stderr.getvalue())

    def test_shell_daemon_oserror_exits_cleanly(self) -> None:
        stderr = io.StringIO()
        cmd = shell.Command(Namespace(show=False, log=False, kill=False, restart=False, message=None, daemon=True, log_rules=None))
        with (
            mock.patch("helysium.utils.deps.shutil.which", return_value="/usr/bin/qs"),
            mock.patch("helysium.subcommands.shell.subprocess.run", side_effect=OSError("exec failed")),
            contextlib.redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                cmd.run()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("exec failed", stderr.getvalue())

    def test_shell_foreground_success_returns_cleanly(self) -> None:
        stdout = io.StringIO()
        fake_proc = mock.MagicMock()
        fake_proc.stdout = io.StringIO("shell started\n")
        fake_proc.wait.return_value = 0
        cmd = shell.Command(Namespace(show=False, log=False, kill=False, restart=False, message=None, daemon=False, log_rules=None))
        with (
            mock.patch("helysium.utils.deps.shutil.which", return_value="/usr/bin/qs"),
            mock.patch("helysium.subcommands.shell.subprocess.Popen", return_value=fake_proc) as popen_mock,
            contextlib.redirect_stdout(stdout),
        ):
            cmd.run()
        popen_mock.assert_called_once_with(
            ["qs", "-c", "helysium", "-n"],
            stdout=shell.subprocess.PIPE,
            universal_newlines=True,
        )
        fake_proc.wait.assert_called_once_with()
        self.assertEqual(stdout.getvalue(), "shell started\n")

    def test_shell_foreground_nonzero_exit_propagates_failure(self) -> None:
        stderr = io.StringIO()
        fake_proc = mock.MagicMock()
        fake_proc.stdout = io.StringIO("")
        fake_proc.wait.return_value = 2
        cmd = shell.Command(Namespace(show=False, log=False, kill=False, restart=False, message=None, daemon=False, log_rules=None))
        with (
            mock.patch("helysium.utils.deps.shutil.which", return_value="/usr/bin/qs"),
            mock.patch("helysium.subcommands.shell.subprocess.Popen", return_value=fake_proc),
            contextlib.redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                cmd.run()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("exited with code 2", stderr.getvalue())

    def test_shell_foreground_oserror_exits_cleanly(self) -> None:
        stderr = io.StringIO()
        cmd = shell.Command(Namespace(show=False, log=False, kill=False, restart=False, message=None, daemon=False, log_rules=None))
        with (
            mock.patch("helysium.utils.deps.shutil.which", return_value="/usr/bin/qs"),
            mock.patch("helysium.subcommands.shell.subprocess.Popen", side_effect=OSError("spawn failed")),
            contextlib.redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as ctx:
                cmd.run()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("spawn failed", stderr.getvalue())
        self.assertNotIn("Traceback", stderr.getvalue())

    def test_notify_missing_notify_send_warns_and_returns_empty(self) -> None:
        stderr = io.StringIO()
        with (
            mock.patch("helysium.utils.deps.shutil.which", return_value=None),
            mock.patch("helysium.utils.notify.subprocess.run") as run_mock,
            contextlib.redirect_stderr(stderr),
        ):
            res = notify.notify("Title", "Body")
        self.assertEqual(res, "")
        run_mock.assert_not_called()
        out = stderr.getvalue()
        self.assertIn("notify-send", out)
        self.assertIn("libnotify", out)

    def test_close_notification_missing_gdbus_warns_cleanly(self) -> None:
        stderr = io.StringIO()
        with (
            mock.patch("helysium.utils.deps.shutil.which", return_value=None),
            mock.patch("helysium.utils.notify.subprocess.run") as run_mock,
            contextlib.redirect_stderr(stderr),
        ):
            notify.close_notification("42")
        run_mock.assert_not_called()
        out = stderr.getvalue()
        self.assertIn("gdbus", out)
        self.assertIn("glib2", out)

    def test_close_notification_empty_id_is_silent_noop(self) -> None:
        stderr = io.StringIO()
        with (
            mock.patch("helysium.utils.deps.shutil.which", return_value=None),
            contextlib.redirect_stderr(stderr),
        ):
            notify.close_notification("")
        self.assertEqual(stderr.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
