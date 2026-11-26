import contextlib
import io
import json
import os
import socket
import stat
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from helysium import parser
from helysium.subcommands import doctor
from helysium.utils import hypr
from helysium.utils.dots.source import DotsSource


class TestDoctorCommand(unittest.TestCase):
    def test_doctor_help(self) -> None:
        stdout = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["helysium", "doctor", "--help"]),
            contextlib.redirect_stdout(stdout),
        ):
            with self.assertRaises(SystemExit) as ctx:
                parser.parse_args()
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("usage: helysium doctor", stdout.getvalue())

    def test_healthy_environment_exits_zero_and_never_touches_network_or_fs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "config/helysium"
            cfg_dir.mkdir(parents=True)
            cli_json = cfg_dir / "cli.json"
            cli_json.write_text('{"theme": {"enableGtk": true}}\n', encoding="utf-8")

            state_path = root / "state/helysium/dots-state.json"
            state_path.parent.mkdir(parents=True)
            state_path.write_text(
                json.dumps({"applied_rev": "abc1234567", "enabled_components": ["hypr"], "packages": {"git": "git"}}),
                encoding="utf-8",
            )

            dots_path = root / "state/helysium/dots"
            dots_path.mkdir(parents=True)
            (dots_path / "manifest.toml").write_text('[[components]]\nname = "hypr"\ndefault = true\n', encoding="utf-8")

            emojis_dir = root / "pkg_data"
            emojis_dir.mkdir()
            (emojis_dir / "emojis.txt").write_text("😀 face\n", encoding="utf-8")

            before_files = sorted(str(p) for p in root.rglob("*"))
            stdout = io.StringIO()
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "XDG_SESSION_TYPE": "wayland",
                        "XDG_CURRENT_DESKTOP": "Hyprland",
                        "XDG_RUNTIME_DIR": tmp,
                        "HYPRLAND_INSTANCE_SIGNATURE": "sig123",
                        "XDG_DATA_HOME": str(root / "data"),
                    },
                ),
                mock.patch.object(doctor, "c_config_dir", cfg_dir),
                mock.patch.object(doctor, "user_config_path", cli_json),
                mock.patch.object(doctor, "dots_state_path", state_path),
                mock.patch.object(doctor, "dots_dir", dots_path),
                mock.patch.object(doctor, "cli_data_dir", emojis_dir),
                mock.patch("helysium.subcommands.doctor.hypr.message", return_value={"tag": "v0.45"}),
                mock.patch("helysium.subcommands.doctor.shutil.which", return_value="/usr/bin/fake"),
                mock.patch("helysium.subcommands.doctor.importlib.util.find_spec", return_value=object()),
                mock.patch.object(DotsSource, "ensure", side_effect=AssertionError("no git clone/fetch allowed")),
                mock.patch.object(socket, "create_connection", side_effect=AssertionError("no network allowed")),
                contextlib.redirect_stdout(stdout),
            ):
                doctor.Command(Namespace()).run()

            after_files = sorted(str(p) for p in root.rglob("*"))
            self.assertEqual(before_files, after_files)
            out = stdout.getvalue()
            self.assertIn("0 ERROR", out)
            self.assertIn("IPC socket reachable", out)

    def test_missing_hyprland_and_optional_deps_produce_warnings_and_exit_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stdout = io.StringIO()
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "XDG_SESSION_TYPE": "",
                        "XDG_CURRENT_DESKTOP": "",
                        "XDG_RUNTIME_DIR": "",
                        "HYPRLAND_INSTANCE_SIGNATURE": "",
                        "XDG_DATA_HOME": str(root / "data"),
                    },
                ),
                mock.patch.object(doctor, "c_config_dir", root / "missing_cfg"),
                mock.patch.object(doctor, "user_config_path", root / "missing_cfg/cli.json"),
                mock.patch.object(doctor, "dots_state_path", root / "missing_state/dots-state.json"),
                mock.patch.object(doctor, "dots_dir", root / "missing_dots"),
                mock.patch.object(doctor, "cli_data_dir", root / "missing_data"),
                mock.patch("helysium.subcommands.doctor.shutil.which", return_value=None),
                mock.patch("helysium.subcommands.doctor.importlib.util.find_spec", return_value=object()),
                contextlib.redirect_stdout(stdout),
            ):
                doctor.Command(Namespace()).run()
            out = stdout.getvalue()
            self.assertIn("0 ERROR", out)
            self.assertIn("Hyprland IPC", out)
            self.assertIn("WARNING", out)
            self.assertIn("SKIPPED", out)

    def test_missing_required_python_dependency_exits_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stdout = io.StringIO()

            def fake_find_spec(name: str):
                return None if name == "PIL" else object()

            with (
                mock.patch.object(doctor, "c_config_dir", root / "missing_cfg"),
                mock.patch.object(doctor, "user_config_path", root / "missing_cfg/cli.json"),
                mock.patch.object(doctor, "dots_state_path", root / "missing_state/dots-state.json"),
                mock.patch.object(doctor, "dots_dir", root / "missing_dots"),
                mock.patch.object(doctor, "cli_data_dir", root / "missing_data"),
                mock.patch("helysium.subcommands.doctor.shutil.which", return_value=None),
                mock.patch("helysium.subcommands.doctor.importlib.util.find_spec", side_effect=fake_find_spec),
                contextlib.redirect_stdout(stdout),
            ):
                with self.assertRaises(SystemExit) as ctx:
                    doctor.Command(Namespace()).run()
            self.assertEqual(ctx.exception.code, 1)
            out = stdout.getvalue()
            self.assertIn("[ERROR  ] Pillow (PIL)", out)
            self.assertIn("python-pillow", out)

    def test_invalid_manifest_and_invalid_cli_json_exit_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "cfg"
            cfg_dir.mkdir()
            bad_cli = cfg_dir / "cli.json"
            bad_cli.write_text("{not valid json", encoding="utf-8")

            dots_path = root / "dots"
            dots_path.mkdir()
            (dots_path / "manifest.toml").write_text("[[components\nbroken", encoding="utf-8")

            stdout = io.StringIO()
            with (
                mock.patch.object(doctor, "c_config_dir", cfg_dir),
                mock.patch.object(doctor, "user_config_path", bad_cli),
                mock.patch.object(doctor, "dots_state_path", root / "no-state.json"),
                mock.patch.object(doctor, "dots_dir", dots_path),
                mock.patch.object(doctor, "cli_data_dir", root / "no-data"),
                mock.patch("helysium.subcommands.doctor.shutil.which", return_value=None),
                mock.patch("helysium.subcommands.doctor.importlib.util.find_spec", return_value=object()),
                contextlib.redirect_stdout(stdout),
            ):
                with self.assertRaises(SystemExit) as ctx:
                    doctor.Command(Namespace()).run()
            self.assertEqual(ctx.exception.code, 1)
            out = stdout.getvalue()
            self.assertIn("invalid JSON", out)
            self.assertIn("invalid or unreadable manifest", out)

    def test_permission_error_on_config_file_is_reported_as_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "cfg"
            cfg_dir.mkdir()
            secret_cli = cfg_dir / "cli.json"
            secret_cli.write_text("{}\n", encoding="utf-8")
            os.chmod(secret_cli, 0)
            stdout = io.StringIO()
            try:
                with (
                    mock.patch.object(doctor, "c_config_dir", cfg_dir),
                    mock.patch.object(doctor, "user_config_path", secret_cli),
                    mock.patch.object(doctor, "dots_state_path", root / "no-state.json"),
                    mock.patch.object(doctor, "dots_dir", root / "no-dots"),
                    mock.patch.object(doctor, "cli_data_dir", root / "no-data"),
                    mock.patch("helysium.subcommands.doctor.shutil.which", return_value=None),
                    mock.patch("helysium.subcommands.doctor.importlib.util.find_spec", return_value=object()),
                    contextlib.redirect_stdout(stdout),
                ):
                    with self.assertRaises(SystemExit) as ctx:
                        doctor.Command(Namespace()).run()
                self.assertEqual(ctx.exception.code, 1)
                self.assertIn("permission denied reading", stdout.getvalue())
            finally:
                os.chmod(secret_cli, stat.S_IRUSR | stat.S_IWUSR)

    def test_hyprland_ipc_error_is_warning_not_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stdout = io.StringIO()
            with (
                mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": tmp, "HYPRLAND_INSTANCE_SIGNATURE": "sig"}),
                mock.patch.object(doctor, "c_config_dir", root / "no-cfg"),
                mock.patch.object(doctor, "user_config_path", root / "no-cfg/cli.json"),
                mock.patch.object(doctor, "dots_state_path", root / "no-state.json"),
                mock.patch.object(doctor, "dots_dir", root / "no-dots"),
                mock.patch.object(doctor, "cli_data_dir", root / "no-data"),
                mock.patch("helysium.subcommands.doctor.hypr.message", side_effect=hypr.HyprlandIPCError("socket refused")),
                mock.patch("helysium.subcommands.doctor.shutil.which", return_value=None),
                mock.patch("helysium.subcommands.doctor.importlib.util.find_spec", return_value=object()),
                contextlib.redirect_stdout(stdout),
            ):
                doctor.Command(Namespace()).run()
            out = stdout.getvalue()
            self.assertIn("[WARNING] Hyprland IPC: socket refused", out)
            self.assertIn("0 ERROR", out)


if __name__ == "__main__":
    unittest.main()
