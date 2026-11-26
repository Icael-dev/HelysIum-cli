import inspect
import io as std_io
import json
import subprocess
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from helysium import parser
from helysium.subcommands import install as install_cmd
from helysium.subcommands import update as update_cmd
from helysium.utils import io, theme
from helysium.utils.dots import manifest as manifest_mod
from helysium.utils.dots import misc, packages


def _sample_colours() -> dict[str, str]:
    keys = [
        "onSurface",
        "surface",
        "secondary",
        "primary",
        "tertiary",
        *(f"term{i}" for i in range(16)),
    ]
    return {k: "1e1e2e" for k in keys}


class TestChromiumRemediation(unittest.TestCase):
    def test_apply_chromium_has_no_sudo_or_etc_writes(self) -> None:
        src = inspect.getsource(theme.apply_chromium)
        self.assertNotIn("sudo", src)
        self.assertNotIn("pkexec", src)
        self.assertNotIn("/etc/", src)
        doc = theme.apply_chromium.__doc__ or ""
        self.assertIn("not guaranteed", doc)

        with mock.patch("subprocess.run") as run_mock, mock.patch("subprocess.Popen") as popen_mock:
            theme.apply_chromium({"surface": "1e1e2e"})
            run_mock.assert_not_called()
            popen_mock.assert_not_called()

    def test_enable_chromium_disabled_by_default_in_apply_colours(self) -> None:
        colours = _sample_colours()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            with (
                mock.patch.object(theme, "c_state_dir", tmp_path),
                mock.patch.object(
                    theme,
                    "get_config",
                    return_value={
                        "theme": {
                            "enableTerm": False,
                            "enableHypr": False,
                            "enableDiscord": False,
                            "enableSpicetify": False,
                            "enablePandora": False,
                            "enableFuzzel": False,
                            "enableBtop": False,
                            "enableNvtop": False,
                            "enableHtop": False,
                            "enableGtk": False,
                            "enableQt": False,
                            "enableWarp": False,
                            "enableZed": False,
                            "enableCava": False,
                        }
                    },
                ),
                mock.patch.object(theme, "apply_user_templates"),
                mock.patch.object(theme, "apply_chromium") as chromium_mock,
            ):
                theme.apply_colours(colours, "dark")
                chromium_mock.assert_not_called()

    def test_apply_gtk_preserved(self) -> None:
        colours = _sample_colours()
        with (
            mock.patch.object(theme, "gen_replace", return_value="/* css */"),
            mock.patch.object(theme, "atomic_write") as write_mock,
            mock.patch.object(theme, "sync_papirus_colors") as papirus_mock,
            mock.patch("subprocess.run") as run_mock,
        ):
            theme.apply_gtk(colours, "dark", "Papirus-Dark")
            self.assertEqual(write_mock.call_count, 4)
            self.assertEqual(run_mock.call_count, 3)
            papirus_mock.assert_called_once_with(colours["primary"])


class TestColourValidation(unittest.TestCase):
    def test_validate_hex_colour_accepts_valid_formats(self) -> None:
        self.assertEqual(theme.validate_hex_colour("1e1e2e"), "1e1e2e")
        self.assertEqual(theme.validate_hex_colour("#1e1e2e"), "1e1e2e")
        self.assertEqual(theme.validate_hex_colour("  #A0B1C2 "), "A0B1C2")

    def test_validate_hex_colour_rejects_invalid_inputs(self) -> None:
        invalid_values = [
            "",
            "12345",
            "1234567",
            "#1234567",
            "gggggg",
            "1e1e2e\x1b]52;c;Y2F0IC9ldGMvcGFzc3dk\x07",
            "1e1e2e;rm -rf /",
            None,
            123456,
        ]
        for val in invalid_values:
            with self.subTest(val=val):
                with self.assertRaises(ValueError):
                    theme.validate_hex_colour(val)  # type: ignore[arg-type]

    def test_hex_to_ansi_validates_colour_and_indices(self) -> None:
        seq = theme.hex_to_ansi("#ff00aa", 4, 16)
        self.assertEqual(seq, "\x1b]4;16;rgb:ff/00/aa\x1b\\")

        with self.assertRaises(ValueError):
            theme.hex_to_ansi("invalid", 10)
        with self.assertRaises(ValueError):
            theme.hex_to_ansi("ff00aa")
        with self.assertRaises(ValueError):
            theme.hex_to_ansi("ff00aa", -1)
        with self.assertRaises(ValueError):
            theme.hex_to_ansi("ff00aa", True)

    def test_apply_terms_refuses_invalid_sequences_without_writing_pts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            with (
                mock.patch.object(theme, "c_state_dir", tmp_path),
                mock.patch("os.open") as open_mock,
                mock.patch("os.write") as write_mock,
                redirect_stdout(std_io.StringIO()),
            ):
                theme.apply_terms("\x1b]52;c;malicious\x07")
                self.assertFalse((tmp_path / "sequences.txt").exists())
                open_mock.assert_not_called()
                write_mock.assert_not_called()

    def test_apply_terms_writes_valid_sequences(self) -> None:
        seqs = theme.gen_sequences(_sample_colours())
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_pts = tmp_path / "pts"
            fake_pts.mkdir()
            (fake_pts / "0").write_text("")
            (fake_pts / "ptmx").write_text("")

            real_Path = theme.Path

            def patched_path(arg: str | Path) -> Path:
                if str(arg) == "/dev/pts":
                    return fake_pts
                return real_Path(arg)

            with (
                mock.patch.object(theme, "c_state_dir", tmp_path),
                mock.patch.object(theme, "Path", side_effect=patched_path),
                mock.patch("os.open", return_value=99) as open_mock,
                mock.patch("os.write") as write_mock,
                mock.patch("os.close") as close_mock,
            ):
                theme.apply_terms(seqs)
                self.assertEqual((tmp_path / "sequences.txt").read_text(), seqs)
                open_mock.assert_called_once()
                write_mock.assert_called_once_with(99, seqs.encode())
                close_mock.assert_called_once_with(99)


class TestDefaultConfirmations(unittest.TestCase):
    def setUp(self) -> None:
        io._disable_input = False

    def tearDown(self) -> None:
        io._disable_input = False

    def test_confirm_defaults_to_false(self) -> None:
        sig = inspect.signature(io.confirm)
        self.assertIs(sig.parameters["default"].default, False)

        io.disable_input()
        with redirect_stdout(std_io.StringIO()):
            self.assertFalse(io.confirm("Dangerous action?"))
            self.assertTrue(io.confirm("Safe backup?", default=True))


class TestAurDependencies(unittest.TestCase):
    def setUp(self) -> None:
        io._disable_input = False

    def tearDown(self) -> None:
        io._disable_input = False

    def test_missing_dependencies_uses_pacman_deptest(self) -> None:
        inst = packages.ArchInstaller("paru", noconfirm=False)
        # Exit 0 -> all satisfied (simple, versioned, and virtual provides)
        with mock.patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess(["pacman", "-T"], 0, stdout="", stderr=""),
        ) as run_mock:
            missing = inst.missing_dependencies(["git", "bash>=5.0", "sh"])
            self.assertEqual(missing, [])
            run_mock.assert_called_once_with(
                ["pacman", "-T", "git", "bash>=5.0", "sh"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )

        # Exit 127 -> returns exact unsatisfied specs from stdout
        with mock.patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess(
                ["pacman", "-T"], 127, stdout="foo>=2.0\nvirtual-bar\n", stderr=""
            ),
        ):
            missing = inst.missing_dependencies(["git", "foo>=2.0", "virtual-bar"])
            self.assertEqual(missing, ["foo>=2.0", "virtual-bar"])

        # Other exit code -> raises PackageError
        with mock.patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess(["pacman", "-T"], 1, stdout="", stderr="db error"),
        ):
            with self.assertRaises(packages.PackageError):
                inst.missing_dependencies(["git"])

    def test_query_identifies_real_installed_package_name_for_virtual_and_versioned(self) -> None:
        inst = packages.ArchInstaller("paru", noconfirm=False)
        with mock.patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess(["pacman", "-Q", "awk"], 0, stdout="gawk 5.3.1-1\n"),
        ):
            self.assertEqual(inst.query("awk"), ("gawk", "5.3.1-1"))
            # installed_version checks exact pkgname match, so virtual 'awk' != 'gawk'
            self.assertIsNone(inst.installed_version("awk"))

        with mock.patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess(["pacman", "-Q", "gawk"], 0, stdout="gawk 5.3.1-1\n"),
        ):
            self.assertEqual(inst.installed_version("gawk"), "5.3.1-1")

    def test_dependencies_already_installed_simple_versioned_and_virtual(self) -> None:
        inst = packages.ArchInstaller("paru", noconfirm=False)
        with (
            mock.patch.object(inst, "missing_dependencies", return_value=[]) as deptest_mock,
            mock.patch.object(packages, "confirm") as confirm_mock,
            mock.patch("subprocess.run") as run_mock,
        ):
            res = inst.resolve_dependencies(["git", "bash>=5.0", "sh"])
            self.assertEqual(res.status, packages.DependencyStatus.ALREADY_INSTALLED)
            self.assertTrue(res.ok)
            self.assertEqual(res.already_installed, ["git", "bash>=5.0", "sh"])
            self.assertEqual(res.newly_installed, [])
            deptest_mock.assert_called_once_with(["git", "bash>=5.0", "sh"])
            confirm_mock.assert_not_called()
            run_mock.assert_not_called()

    def test_dependencies_installed_successfully(self) -> None:
        inst = packages.ArchInstaller("paru", noconfirm=False)
        # First call to missing_dependencies returns ["bar>=1.2", "virtual-prov"]; second returns []
        with (
            mock.patch.object(
                inst,
                "missing_dependencies",
                side_effect=[["bar>=1.2", "virtual-prov"], []],
            ) as deptest_mock,
            mock.patch.object(packages, "confirm", return_value=True) as confirm_mock,
            mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as run_mock,
        ):
            res = inst.resolve_dependencies(["foo", "bar>=1.2", "virtual-prov"])
            self.assertEqual(res.status, packages.DependencyStatus.INSTALLED)
            self.assertTrue(res.ok)
            self.assertEqual(res.already_installed, ["foo"])
            self.assertEqual(res.newly_installed, ["bar>=1.2", "virtual-prov"])
            self.assertEqual(deptest_mock.call_count, 2)
            confirm_mock.assert_called_once()
            run_mock.assert_called_once_with(
                ["paru", "-S", "--needed", "--asdeps", "bar>=1.2", "virtual-prov"],
                check=True,
            )

    def test_dependencies_declined(self) -> None:
        inst = packages.ArchInstaller("paru", noconfirm=False)
        with (
            mock.patch.object(inst, "missing_dependencies", return_value=["missing-aur>=2.0"]),
            mock.patch.object(packages, "confirm", return_value=False) as confirm_mock,
            mock.patch("subprocess.run") as run_mock,
            redirect_stdout(std_io.StringIO()),
        ):
            res = inst.resolve_dependencies(["foo", "missing-aur>=2.0"])
            self.assertEqual(res.status, packages.DependencyStatus.DECLINED)
            self.assertFalse(res.ok)
            self.assertEqual(res.already_installed, ["foo"])
            self.assertEqual(res.declined, ["missing-aur>=2.0"])
            confirm_mock.assert_called_once()
            run_mock.assert_not_called()

    def test_dependencies_missing_or_failed(self) -> None:
        inst = packages.ArchInstaller("paru", noconfirm=False)
        # Even if helper exits 0, pacman -T still reports ghost-pkg>=1.0 as missing -> FAILED
        with (
            mock.patch.object(
                inst,
                "missing_dependencies",
                side_effect=[["ghost-pkg>=1.0"], ["ghost-pkg>=1.0"]],
            ),
            mock.patch.object(packages, "confirm", return_value=True),
            mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)),
        ):
            res = inst.resolve_dependencies(["ghost-pkg>=1.0"])
            self.assertEqual(res.status, packages.DependencyStatus.FAILED)
            self.assertFalse(res.ok)
            self.assertEqual(res.missing_or_failed, ["ghost-pkg>=1.0"])

        # And in build_install, a failed/missing dependency raises PackageError before makepkg
        with (
            mock.patch.object(
                packages,
                "_read_srcinfo",
                return_value={
                    "pkgname": ["local-pkg"],
                    "depends": ["ghost-pkg>=1.0"],
                    "makedepends": ["cmake"],
                },
            ),
            mock.patch.object(
                inst,
                "missing_dependencies",
                side_effect=[["ghost-pkg>=1.0"], ["ghost-pkg>=1.0"]],
            ),
            mock.patch.object(packages, "confirm", return_value=True),
            mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as run_mock,
        ):
            with self.assertRaises(packages.PackageError):
                inst.build_install(Path("/tmp/fake-local-pkg"))
            self.assertEqual(run_mock.call_count, 1)
            self.assertEqual(run_mock.call_args.args[0][0], "paru")

    def test_install_resolves_virtual_provides_and_raises_if_missing(self) -> None:
        inst = packages.ArchInstaller("paru", noconfirm=False)
        with (
            mock.patch.object(inst, "missing_dependencies", side_effect=[["awk"], ["nonexistent-pkg"]]),
            mock.patch.object(packages, "confirm", return_value=True),
            mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as run_mock,
            mock.patch.object(inst, "query", side_effect=lambda p: ("gawk", "5.3.1-1") if p == "awk" else None),
        ):
            resolved = inst.install(["awk"])
            self.assertEqual(resolved, ["gawk"])
            # -D --asexplicit receives the resolved real package name "gawk"
            self.assertEqual(run_mock.call_args_list[1].args[0], ["paru", "-D", "--asexplicit", "gawk"])

            with self.assertRaises(packages.PackageError):
                inst.install(["nonexistent-pkg"])


class TestHooksProtection(unittest.TestCase):
    def setUp(self) -> None:
        io._disable_input = False

    def tearDown(self) -> None:
        io._disable_input = False

    def _build_manifest(self) -> manifest_mod.Manifest:
        raw = """
post_install = ["echo global-1"]
post_update = ["echo global-update"]

[[components]]
name = "hypr"
default = true
post_install = ["echo hypr-1", "echo hypr-2"]
post_update = ["echo hypr-update"]
"""
        m = manifest_mod.Manifest.parse(raw)
        m.resolve_components()
        return m

    def test_hooks_declined_never_calls_sudo_or_hook(self) -> None:
        m = self._build_manifest()
        buf = std_io.StringIO()
        with (
            mock.patch.object(misc, "confirm", return_value=False) as confirm_mock,
            mock.patch("subprocess.run") as run_mock,
            redirect_stdout(buf),
        ):
            misc.run_hooks(m, "post_install")
            self.assertEqual(confirm_mock.call_count, 3)
            run_mock.assert_not_called()
            out = buf.getvalue()
            self.assertIn("global", out)
            self.assertIn("component:hypr", out)
            self.assertIn("echo global-1", out)

    def test_hooks_noconfirm_ignores_hooks_by_default_without_calling_sudo(self) -> None:
        m = self._build_manifest()
        io.disable_input()
        with (
            mock.patch("subprocess.run") as run_mock,
            redirect_stdout(std_io.StringIO()),
        ):
            misc.run_hooks(m, "post_install")
            run_mock.assert_not_called()

    def test_hooks_authorized_invalidates_sudo_ticket_and_preserves_order(self) -> None:
        m = self._build_manifest()
        with (
            mock.patch.object(misc, "confirm", side_effect=[True, False, True]),
            mock.patch("shutil.which", return_value="/usr/bin/sudo"),
            mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as run_mock,
            redirect_stdout(std_io.StringIO()),
        ):
            misc.run_hooks(m, "post_install")
            self.assertEqual(run_mock.call_count, 4)
            self.assertEqual(run_mock.call_args_list[0].args[0], ["sudo", "-k"])
            self.assertEqual(run_mock.call_args_list[1].args[0], "echo global-1")
            self.assertEqual(run_mock.call_args_list[2].args[0], ["sudo", "-k"])
            self.assertEqual(run_mock.call_args_list[3].args[0], "echo hypr-2")

    def test_hooks_skipped_when_sudo_k_fails_or_raises(self) -> None:
        raw = 'post_install = ["echo first", "echo second"]'
        m = manifest_mod.Manifest.parse(raw)
        m.resolve_components()

        # Case 1: sudo -k returns non-zero (1) -> neither hook is executed
        with (
            mock.patch.object(misc, "confirm", return_value=True),
            mock.patch("shutil.which", return_value="/usr/bin/sudo"),
            mock.patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(["sudo", "-k"], 1),
            ) as run_mock,
            redirect_stdout(std_io.StringIO()),
        ):
            misc.run_hooks(m, "post_install")
            self.assertEqual(run_mock.call_count, 2)
            for call in run_mock.call_args_list:
                self.assertEqual(call.args[0], ["sudo", "-k"])

        # Case 2: sudo -k raises OSError -> hook is not executed
        with (
            mock.patch.object(misc, "confirm", return_value=True),
            mock.patch("shutil.which", return_value="/usr/bin/sudo"),
            mock.patch("subprocess.run", side_effect=OSError("exec failed")) as run_mock,
            redirect_stdout(std_io.StringIO()),
        ):
            misc.run_hooks(m, "post_install")
            self.assertEqual(run_mock.call_count, 2)

    def test_hooks_run_when_sudo_not_installed(self) -> None:
        raw = 'post_install = ["echo no-sudo-env"]'
        m = manifest_mod.Manifest.parse(raw)
        m.resolve_components()

        with (
            mock.patch.object(misc, "confirm", return_value=True),
            mock.patch("shutil.which", return_value=None),
            mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as run_mock,
            redirect_stdout(std_io.StringIO()),
        ):
            misc.run_hooks(m, "post_install")
            run_mock.assert_called_once()
            self.assertEqual(run_mock.call_args.args[0], "echo no-sudo-env")

    def test_hooks_escapes_control_chars_in_display_without_modifying_executed_command(self) -> None:
        malicious_cmd = "echo evil\x1b[2K\rharmless\x07\n\tfin"
        m = manifest_mod.Manifest(
            components={
                "hypr": manifest_mod.ManifestComponent(
                    name="hypr",
                    default=True,
                    post_install=[malicious_cmd],
                )
            }
        )
        m.resolve_components()

        buf = std_io.StringIO()
        captured_prompts: list[str] = []

        def fake_confirm(msg: str, prefix: bool = True, default: bool = False) -> bool:
            captured_prompts.append(msg)
            return True

        with (
            mock.patch.object(misc, "confirm", side_effect=fake_confirm),
            mock.patch("shutil.which", return_value=None),
            mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as run_mock,
            redirect_stdout(buf),
        ):
            misc.run_hooks(m, "post_install")
            # Provenance is preserved and control chars are escaped in confirm prompt and stdout
            self.assertEqual(len(captured_prompts), 1)
            self.assertIn("component:hypr", captured_prompts[0])
            self.assertIn("\\x1b[2K\\rharmless\\x07\\n\\tfin", captured_prompts[0])
            self.assertNotIn("\x07", captured_prompts[0])
            self.assertNotIn("\r", captured_prompts[0])
            out = buf.getvalue()
            self.assertIn("component:hypr", out)
            self.assertIn("\\x1b[2K\\rharmless\\x07\\n\\tfin", out)
            self.assertNotIn("\x07", out)
            # Executed command is unmodified
            run_mock.assert_called_once()
            self.assertEqual(run_mock.call_args.args[0], malicious_cmd)

    def test_empty_hooks_never_calls_sudo(self) -> None:
        m = self._build_manifest()
        with mock.patch("subprocess.run") as run_mock:
            misc.run_hooks(m, "post_package")
            run_mock.assert_not_called()


class TestPackageSeparationAndConfirmation(unittest.TestCase):
    def setUp(self) -> None:
        io._disable_input = False

    def tearDown(self) -> None:
        io._disable_input = False

    def test_arch_installer_does_not_set_implicit_noconfirm_flag(self) -> None:
        inst = packages.ArchInstaller("paru", noconfirm=True)
        self.assertEqual(inst.flags, [])

    def test_noconfirm_does_not_bypass_privileged_confirmations(self) -> None:
        inst = packages.ArchInstaller("paru", noconfirm=True)
        io.disable_input()

        with (
            mock.patch("subprocess.run") as run_mock,
            mock.patch.object(inst, "is_installed", return_value=True),
            mock.patch.object(inst, "missing_dependencies", side_effect=lambda deps: list(deps)),
            mock.patch.object(
                packages,
                "_read_srcinfo",
                return_value={"pkgname": ["test-pkg"], "depends": ["dep-pkg"]},
            ),
            redirect_stdout(std_io.StringIO()),
        ):
            with self.assertRaises(packages.PackageInstallDeclined) as ctx:
                inst.install(["firefox"])
            self.assertEqual(ctx.exception.declined, ["firefox"])
            self.assertFalse(inst.remove(["firefox"]))
            self.assertEqual(inst.build_install(Path("/tmp/fake-pkg")), [])
            inst.system_update()
            with self.assertRaises(packages.PackageError):
                packages._install_aur_helper("paru", noconfirm=True)
            run_mock.assert_not_called()

    def test_build_install_aborts_if_dependency_confirmation_declined(self) -> None:
        inst = packages.ArchInstaller("paru", noconfirm=False)
        with (
            mock.patch.object(packages, "confirm", side_effect=[True, False]) as confirm_mock,
            mock.patch.object(
                packages,
                "_read_srcinfo",
                return_value={"pkgname": ["local-pkg"], "depends": ["aur-dep"]},
            ),
            mock.patch.object(inst, "missing_dependencies", return_value=["aur-dep"]),
            mock.patch("subprocess.run") as run_mock,
            redirect_stdout(std_io.StringIO()),
        ):
            result = inst.build_install(Path("/tmp/fake-local-pkg"))
            self.assertEqual(result, [])
            self.assertEqual(confirm_mock.call_count, 2)
            run_mock.assert_not_called()

    def test_arch_installer_executes_when_confirmed(self) -> None:
        inst = packages.ArchInstaller("paru", noconfirm=False)
        with (
            mock.patch.object(inst, "missing_dependencies", side_effect=lambda deps: list(deps)),
            mock.patch.object(packages, "confirm", return_value=True) as confirm_mock,
            mock.patch("subprocess.run") as run_mock,
            mock.patch.object(inst, "query", side_effect=lambda p: (p, "1.0-1")),
        ):
            resolved = inst.install(["foot"])
            self.assertEqual(resolved, ["foot"])
            confirm_mock.assert_called_once()
            first_cmd = run_mock.call_args_list[0].args[0]
            self.assertEqual(first_cmd, ["paru", "-S", "--needed", "foot"])
            self.assertNotIn("--noconfirm", first_cmd)

    def test_sync_packages_preserves_state_when_removal_or_install_declined(self) -> None:
        args = Namespace(aur_helper=None, noconfirm=False, packages=True, no_packages=False)
        cmd = update_cmd.Command(args)
        inst = packages.ArchInstaller("paru", noconfirm=False)

        current = {"old-pkg": "old-pkg-real", "kept-pkg": "kept-pkg-real"}
        desired = ["kept-pkg", "new-pkg"]

        with (
            mock.patch.object(update_cmd, "prompt_selection", return_value=["old-pkg"]),
            mock.patch.object(inst, "is_installed", return_value=True),
            mock.patch.object(inst, "missing_dependencies", side_effect=lambda deps: list(deps)),
            mock.patch.object(packages, "confirm", return_value=False),
            mock.patch("subprocess.run") as run_mock,
            redirect_stdout(std_io.StringIO()),
        ):
            updated = cmd.sync_packages(inst, current, desired)
            self.assertEqual(updated, current)
            run_mock.assert_not_called()

    def test_noop_installer_remove_and_dots_state_coherence(self) -> None:
        args = Namespace(aur_helper=None, noconfirm=False, packages=True, no_packages=False)
        cmd = update_cmd.Command(args)
        noop = packages.NoopInstaller()

        with redirect_stdout(std_io.StringIO()):
            # Install via NoopInstaller records desired -> desired
            state_pkgs = cmd.sync_packages(noop, {}, ["firefox", "foot"])
            self.assertEqual(state_pkgs, {"firefox": "firefox", "foot": "foot"})

            # Removing firefox via NoopInstaller returns True and updates DotsState coherently
            with mock.patch.object(update_cmd, "prompt_selection", return_value=["firefox"]):
                state_pkgs = cmd.sync_packages(noop, state_pkgs, ["foot"])
                self.assertEqual(state_pkgs, {"foot": "foot"})

    def test_sync_local_packages_preserves_state_when_removal_or_build_declined(self) -> None:
        args = Namespace(aur_helper=None, noconfirm=False, packages=True, no_packages=False)
        cmd = update_cmd.Command(args)
        inst = packages.ArchInstaller("paru", noconfirm=False)

        current = {
            "packages/old-local": ["old-local-pkg"],
            "packages/existing-local": ["existing-local-pkg"],
        }
        desired = ["packages/existing-local", "packages/new-local"]

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "packages/existing-local").mkdir(parents=True)
            (tmp_path / "packages/new-local").mkdir(parents=True)

            fake_source = mock.MagicMock()
            fake_source.working_path.side_effect = lambda rel: tmp_path / rel

            with (
                mock.patch.object(cmd, "outdated_local_packages", return_value=["packages/existing-local"]),
                mock.patch.object(update_cmd, "prompt_selection", return_value=["packages/old-local"]),
                mock.patch.object(
                    packages,
                    "_read_srcinfo",
                    return_value={"pkgname": ["built-pkg"], "depends": []},
                ),
                mock.patch.object(inst, "is_installed", return_value=True),
                mock.patch.object(packages, "confirm", return_value=False),
                mock.patch("subprocess.run") as run_mock,
                redirect_stdout(std_io.StringIO()),
            ):
                updated = cmd.sync_local_packages(inst, fake_source, current, desired)
                self.assertEqual(updated, current)
                run_mock.assert_not_called()

    def test_update_no_hooks_skips_post_update(self) -> None:
        for no_hooks in (True, False):
            with self.subTest(no_hooks=no_hooks):
                args = Namespace(
                    aur_helper=None,
                    noconfirm=True,
                    packages=False,
                    no_packages=False,
                    no_hooks=no_hooks,
                )
                cmd = update_cmd.Command(args)

                fake_state = mock.MagicMock()
                fake_state.applied_rev = "old_rev"
                fake_state.deployed_files = {}
                fake_state.packages = {}
                fake_state.local_packages = {}
                fake_state.aur_helper = "paru"

                fake_source = mock.MagicMock()
                fake_manifest = mock.MagicMock()
                fake_manifest.enabled_entries.return_value = []
                fake_manifest.enabled_packages.return_value = ["foot"]
                fake_manifest.enabled_local_packages.return_value = []
                fake_manifest.enabled_components = ["core"]

                fake_changeset = mock.MagicMock()
                fake_changeset.deletes = []
                fake_changeset.stale = []
                fake_changeset.untracked = []
                fake_changeset.remap = []

                with (
                    mock.patch.object(update_cmd.DotsState, "load", return_value=fake_state),
                    mock.patch.object(update_cmd.PackageInstaller, "get") as pkg_get_mock,
                    mock.patch.object(cmd, "fetch_manifest", return_value=(fake_source, "new_rev", fake_manifest)),
                    mock.patch.object(update_cmd.Changeset, "compute", return_value=fake_changeset),
                    mock.patch.object(cmd, "deploy_changeset", return_value=([], [], {})),
                    mock.patch.object(update_cmd, "run_hooks") as hooks_mock,
                    mock.patch.object(cmd, "summarize"),
                    redirect_stdout(std_io.StringIO()),
                ):
                    cmd.run()
                    pkg_get_mock.assert_not_called()
                    if no_hooks:
                        hooks_mock.assert_not_called()
                    else:
                        hooks_mock.assert_called_once_with(fake_manifest, "post_update")

    def test_install_no_hooks_explicitly_skips_post_package_and_post_install(self) -> None:
        fake_source = mock.MagicMock()
        fake_manifest = mock.MagicMock()
        fake_manifest.enabled_components = ["core"]

        # When no_packages=False and no_hooks=True: install_packages runs, but NEITHER post_package NOR post_install runs
        args_no_hooks = Namespace(
            aur_helper=None,
            enable_components="core",
            disable_components=None,
            no_packages=False,
            no_hooks=True,
            noconfirm=True,
        )
        cmd_no_hooks = install_cmd.Command(args_no_hooks)
        with (
            mock.patch.object(cmd_no_hooks, "print_greeting"),
            mock.patch.object(cmd_no_hooks, "create_backup"),
            mock.patch.object(cmd_no_hooks, "fetch_manifest", return_value=(fake_source, "tip_rev", fake_manifest)),
            mock.patch.object(
                cmd_no_hooks,
                "install_packages",
                return_value=(packages.NoopInstaller(), {}, {}),
            ) as install_pkgs_mock,
            mock.patch.object(install_cmd, "run_hooks") as hooks_mock,
            mock.patch.object(cmd_no_hooks, "deploy_configs", return_value={}),
            mock.patch.object(install_cmd.DotsState, "save"),
            mock.patch.object(cmd_no_hooks, "print_done"),
        ):
            cmd_no_hooks.run()
            install_pkgs_mock.assert_called_once()
            hooks_mock.assert_not_called()

        # When no_packages=False and no_hooks=False: BOTH post_package AND post_install run in order
        args_with_hooks = Namespace(
            aur_helper=None,
            enable_components="core",
            disable_components=None,
            no_packages=False,
            no_hooks=False,
            noconfirm=True,
        )
        cmd_with_hooks = install_cmd.Command(args_with_hooks)
        with (
            mock.patch.object(cmd_with_hooks, "print_greeting"),
            mock.patch.object(cmd_with_hooks, "create_backup"),
            mock.patch.object(cmd_with_hooks, "fetch_manifest", return_value=(fake_source, "tip_rev", fake_manifest)),
            mock.patch.object(
                cmd_with_hooks,
                "install_packages",
                return_value=(packages.NoopInstaller(), {}, {}),
            ),
            mock.patch.object(install_cmd, "run_hooks") as hooks_mock,
            mock.patch.object(cmd_with_hooks, "deploy_configs", return_value={}),
            mock.patch.object(install_cmd.DotsState, "save"),
            mock.patch.object(cmd_with_hooks, "print_done"),
        ):
            cmd_with_hooks.run()
            self.assertEqual(
                hooks_mock.call_args_list,
                [
                    mock.call(fake_manifest, "post_package"),
                    mock.call(fake_manifest, "post_install"),
                ],
            )

    def test_parser_package_and_hook_flags(self) -> None:
        with mock.patch("sys.argv", ["helysium", "update", "--packages", "--no-hooks"]):
            _, parsed = parser.parse_args()
            self.assertTrue(parsed.packages)
            self.assertFalse(parsed.no_packages)
            self.assertTrue(parsed.no_hooks)

        with mock.patch("sys.argv", ["helysium", "install", "--no-packages", "--no-hooks"]):
            _, parsed = parser.parse_args()
            self.assertTrue(parsed.no_packages)
            self.assertTrue(parsed.no_hooks)

        with mock.patch("sys.argv", ["helysium", "update", "--packages", "--no-packages"]):
            with self.assertRaises(SystemExit) as ctx, redirect_stdout(std_io.StringIO()):
                parser.parse_args()
            self.assertEqual(ctx.exception.code, 2)


def _create_mock_system_papirus(sys_icons: Path) -> None:
    for variant in ("Papirus", "Papirus-Dark", "Papirus-Light"):
        vdir = sys_icons / variant
        vdir.mkdir(parents=True, exist_ok=True)
        (vdir / "index.theme").write_text(f"[Icon Theme]\nName={variant}\n", encoding="utf-8")

    for size in ("22x22", "24x24", "32x32", "48x48", "64x64"):
        places = sys_icons / "Papirus" / size / "places"
        places.mkdir(parents=True, exist_ok=True)
        for col in ("blue", "violet"):
            (places / f"folder-{col}.svg").write_text("<svg/>", encoding="utf-8")
            (places / f"folder-{col}-documents.svg").write_text("<svg/>", encoding="utf-8")
            (places / f"user-{col}-desktop.svg").write_text("<svg/>", encoding="utf-8")
        (places / "folder.svg").symlink_to("folder-blue.svg")
        (places / "folder-documents.svg").symlink_to("folder-blue-documents.svg")
        (places / "user-desktop.svg").symlink_to("user-blue-desktop.svg")

        apps = sys_icons / "Papirus" / size / "apps"
        apps.mkdir(parents=True, exist_ok=True)
        (apps / "app.svg").write_text("<svg/>", encoding="utf-8")

    (sys_icons / "Papirus" / "16x16" / "places").mkdir(parents=True, exist_ok=True)
    (sys_icons / "Papirus" / "16x16" / "places" / "folder.svg").write_text("<svg/>", encoding="utf-8")
    (sys_icons / "Papirus" / "16x16@2x").symlink_to("16x16")

    (sys_icons / "Papirus" / "96x96").mkdir(parents=True, exist_ok=True)
    (sys_icons / "Papirus" / "96x96" / "places").symlink_to("../48x48/places")
    (sys_icons / "Papirus" / "128x128").mkdir(parents=True, exist_ok=True)
    (sys_icons / "Papirus" / "128x128" / "places").symlink_to("../64x64/places")

    for size in ("22x22", "24x24"):
        actions = sys_icons / "Papirus-Dark" / size / "actions"
        actions.mkdir(parents=True, exist_ok=True)
        (actions / "act.svg").write_text("<svg/>", encoding="utf-8")
        (sys_icons / "Papirus-Dark" / size / "places").symlink_to(f"../../Papirus/{size}/places")
    (sys_icons / "Papirus-Dark" / "48x48").symlink_to("../Papirus/48x48")

    panel = sys_icons / "Papirus-Light" / "22x22" / "panel"
    panel.mkdir(parents=True, exist_ok=True)
    (panel / "pan.svg").write_text("<svg/>", encoding="utf-8")
    (sys_icons / "Papirus-Light" / "22x22" / "places").symlink_to("../../Papirus/22x22/places")
    (sys_icons / "Papirus-Light" / "48x48").symlink_to("../Papirus/48x48")


class TestPapirusAndGVariant(unittest.TestCase):
    def test_no_sudo_in_sync_papirus_colors_and_readme_cleaned(self) -> None:
        src = inspect.getsource(theme.sync_papirus_colors)
        self.assertNotIn("sudo", src)
        self.assertNotIn("pkexec", src)

        readme = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("/etc/sudoers.d/", readme)
        self.assertNotIn("NOPASSWD", readme)

    def test_papirus_overlay_creation_three_variants_relative_symlinks_and_stamp_rebuild(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sys_icons = tmp_path / "sys-icons"
            user_icons = tmp_path / "xdg-data" / "icons"
            _create_mock_system_papirus(sys_icons)

            self.assertFalse(user_icons.exists())
            self.assertTrue(theme.ensure_papirus_user_overlay(user_icons, sys_icons))

            for variant in ("Papirus", "Papirus-Dark", "Papirus-Light"):
                idx = user_icons / variant / "index.theme"
                self.assertTrue(idx.is_file())
                self.assertFalse(idx.is_symlink())

            stamp_path = user_icons / "Papirus" / ".helysium-overlay-stamp"
            self.assertTrue(stamp_path.is_file())
            initial_stamp = stamp_path.read_text(encoding="utf-8").strip()
            self.assertTrue(initial_stamp)

            user_papirus_real = (user_icons / "Papirus").resolve()
            for rel in (
                "Papirus/96x96/places",
                "Papirus/128x128/places",
                "Papirus-Dark/48x48/places",
                "Papirus-Dark/22x22/places",
                "Papirus-Dark/24x24/places",
                "Papirus-Light/48x48/places",
                "Papirus-Light/22x22/places",
            ):
                resolved = (user_icons / rel).resolve()
                self.assertTrue(
                    str(resolved).startswith(str(user_papirus_real) + "/"),
                    f"Expected {rel} ({resolved}) to resolve inside {user_papirus_real}",
                )

            # Non-places category symlinks to system icons
            self.assertEqual(
                (user_icons / "Papirus" / "48x48" / "apps").resolve(),
                (sys_icons / "Papirus" / "48x48" / "apps").resolve(),
            )

            # Stamp obsolete (consistently across all 3 variants) triggers clean rebuild
            for variant in ("Papirus", "Papirus-Dark", "Papirus-Light"):
                (user_icons / variant / ".helysium-overlay-stamp").write_text("0:0:0\n", encoding="utf-8")
            stale_marker = user_icons / "Papirus" / "48x48" / "places" / "stale.svg"
            stale_marker.write_text("stale", encoding="utf-8")
            self.assertTrue(theme.ensure_papirus_user_overlay(user_icons, sys_icons))
            for variant in ("Papirus", "Papirus-Dark", "Papirus-Light"):
                self.assertEqual(
                    (user_icons / variant / ".helysium-overlay-stamp").read_text(encoding="utf-8").strip(),
                    initial_stamp,
                )
            self.assertFalse(stale_marker.exists())

    def test_papirus_overlay_refuses_dangerous_symlinks_and_unrecognized_custom_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sys_icons = tmp_path / "sys-icons"
            _create_mock_system_papirus(sys_icons)

            # 1. Symlinked icons_root
            real_target = tmp_path / "real-target"
            real_target.mkdir()
            sym_root = tmp_path / "sym-icons"
            sym_root.symlink_to(real_target)
            self.assertFalse(theme.ensure_papirus_user_overlay(sym_root, sys_icons))

            # 2. Symlinked variant dir
            user2 = tmp_path / "user2" / "icons"
            user2.mkdir(parents=True)
            (user2 / "Papirus").symlink_to(real_target)
            self.assertFalse(theme.ensure_papirus_user_overlay(user2, sys_icons))

            # 3. Symlinked stamp file
            user3 = tmp_path / "user3" / "icons"
            (user3 / "Papirus").mkdir(parents=True)
            victim = tmp_path / "victim.txt"
            victim.write_text("do-not-overwrite", encoding="utf-8")
            (user3 / "Papirus" / ".helysium-overlay-stamp").symlink_to(victim)
            self.assertFalse(theme.ensure_papirus_user_overlay(user3, sys_icons))
            self.assertEqual(victim.read_text(encoding="utf-8"), "do-not-overwrite")

            # 4. Unrecognized custom user Papirus-Dark directory without stamp -> refused, preserved
            user4 = tmp_path / "user4" / "icons"
            custom_file = user4 / "Papirus-Dark" / "my-custom.svg"
            custom_file.parent.mkdir(parents=True)
            custom_file.write_text("keep-me", encoding="utf-8")
            self.assertFalse(theme.ensure_papirus_user_overlay(user4, sys_icons))
            self.assertEqual(custom_file.read_text(encoding="utf-8"), "keep-me")

    def test_sync_papirus_colors_runs_without_sudo_and_preserves_system_icons(self) -> None:
        import os

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sys_icons = tmp_path / "sys-icons"
            user_icons = tmp_path / "home" / ".local" / "share" / "icons"
            _create_mock_system_papirus(sys_icons)

            with (
                mock.patch("shutil.which", return_value="/usr/bin/papirus-folders"),
                mock.patch("subprocess.Popen") as popen_mock,
            ):
                theme.sync_papirus_colors("8040ff", user_icons_root=user_icons, system_icons_root=sys_icons)
                popen_mock.assert_called_once()
                cmd = popen_mock.call_args.args[0]
                self.assertEqual(cmd[0], "papirus-folders")
                self.assertNotIn("sudo", cmd)
                self.assertNotIn("pkexec", cmd)
                self.assertIn("-t", cmd)
                self.assertIn(str(user_icons / "Papirus"), cmd)
                self.assertIn("-C", cmd)
                self.assertIn("-u", cmd)

            # Behavioral test with real papirus-folders if installed on host
            import shutil

            if shutil.which("papirus-folders"):
                fake_bin = tmp_path / "bin"
                fake_bin.mkdir()
                sudo_log = tmp_path / "sudo.log"
                fake_sudo = fake_bin / "sudo"
                fake_sudo.write_text(f'#!/bin/sh\necho "sudo $*" >> "{sudo_log}"\nexit 1\n', encoding="utf-8")
                fake_sudo.chmod(0o755)

                env = {
                    **os.environ,
                    "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
                    "USER_HOME": str(tmp_path / "home"),
                    "XDG_CONFIG_HOME": str(tmp_path / "home" / ".config"),
                }
                res = subprocess.run(
                    ["papirus-folders", "-t", str(user_icons / "Papirus"), "-C", "violet", "--once"],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(res.returncode, 0, msg=res.stderr)
                self.assertFalse(sudo_log.exists(), "sudo must never be called")
                self.assertEqual(os.readlink(user_icons / "Papirus" / "48x48" / "places" / "folder.svg"), "folder-violet.svg")
                self.assertEqual(os.readlink(user_icons / "Papirus-Dark" / "22x22" / "places" / "folder.svg"), "folder-violet.svg")
                self.assertEqual(os.readlink(user_icons / "Papirus-Light" / "22x22" / "places" / "folder.svg"), "folder-violet.svg")
                # System icons untouched
                self.assertEqual(os.readlink(sys_icons / "Papirus" / "48x48" / "places" / "folder.svg"), "folder-blue.svg")

    def test_gvariant_serialization_escaping_validation_and_glib_parse(self) -> None:
        import ctypes

        cases = [
            ("Papirus-Dark", "'Papirus-Dark'"),
            ("", "''"),
            ("it's a theme", r"'it\'s a theme'"),
            ('say "hi"', "'say \"hi\"'"),
            (r"back\slash", r"'back\\slash'"),
            ("mix ' \" \\ end", r"""'mix \' " \\ end'"""),
        ]
        for raw, expected in cases:
            self.assertEqual(theme.format_gvariant_string(raw), expected)

        invalid_inputs = [
            "line\nbreak",
            "carriage\rreturn",
            "tab\tchar",
            "null\x00byte",
            "del\x7fchar",
            "esc\x1bchar",
            "c1\u0085char",
            "surrogate\ud800high",
            "surrogate\udfffend",
        ]
        for bad in invalid_inputs:
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ValueError):
                    theme.format_gvariant_string(bad)

        # Verify apply_gtk uses format_gvariant_string for dconf write
        with (
            mock.patch.object(theme, "gen_replace", return_value="/* css */"),
            mock.patch.object(theme, "atomic_write"),
            mock.patch.object(theme, "sync_papirus_colors"),
            mock.patch("subprocess.run") as run_mock,
        ):
            theme.apply_gtk(_sample_colours(), "dark", "O'Reilly\\Icons")
            icon_call = run_mock.call_args_list[2].args[0]
            self.assertEqual(
                icon_call,
                ["dconf", "write", "/org/gnome/desktop/interface/icon-theme", r"'O\'Reilly\\Icons'"],
            )

        # Verify with real GLib g_variant_parse if libglib-2.0 is available
        try:
            glib = ctypes.CDLL("libglib-2.0.so.0")
        except OSError:
            glib = None

        if glib is not None:
            glib.g_variant_parse.argtypes = [
                ctypes.c_void_p,
                ctypes.c_char_p,
                ctypes.c_char_p,
                ctypes.c_char_p,
                ctypes.c_void_p,
            ]
            glib.g_variant_parse.restype = ctypes.c_void_p
            glib.g_variant_get_string.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            glib.g_variant_get_string.restype = ctypes.c_char_p
            glib.g_variant_unref.argtypes = [ctypes.c_void_p]

            for raw, _ in cases:
                serialized = theme.format_gvariant_string(raw)
                parsed = glib.g_variant_parse(None, serialized.encode("utf-8"), None, None, None)
                self.assertTrue(parsed, f"g_variant_parse failed for {serialized!r}")
                roundtrip = glib.g_variant_get_string(parsed, None).decode("utf-8")
                glib.g_variant_unref(parsed)
                self.assertEqual(roundtrip, raw)


def _snapshot_tree(root: Path) -> dict[str, tuple[str, bytes | str]]:
    """Capture an exact snapshot (type + content/link target) of all entries under root."""
    import os

    snap: dict[str, tuple[str, bytes | str]] = {}
    if not root.exists():
        return snap
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dp = Path(dirpath)
        for name in sorted(dirnames):
            p = dp / name
            rel = str(p.relative_to(root))
            if p.is_symlink():
                snap[rel] = ("symlink", os.readlink(p))
            else:
                snap[rel] = ("dir", "")
        for name in sorted(filenames):
            p = dp / name
            rel = str(p.relative_to(root))
            if p.is_symlink():
                snap[rel] = ("symlink", os.readlink(p))
            else:
                snap[rel] = ("file", p.read_bytes())
    return snap


class TestPapirusTransactionGuardAndVariantCoherence(unittest.TestCase):
    def _build_initial_overlay(self, tmp_path: Path) -> tuple[Path, Path, str]:
        sys_icons = tmp_path / "sys-icons"
        user_icons = tmp_path / "xdg-data" / "icons"
        _create_mock_system_papirus(sys_icons)
        self.assertTrue(theme.ensure_papirus_user_overlay(user_icons, sys_icons))
        stamp = (user_icons / "Papirus" / ".helysium-overlay-stamp").read_text(encoding="utf-8").strip()
        return sys_icons, user_icons, stamp

    def test_refuses_valid_symlink_and_directory_transaction_journal_without_modifying_files(self) -> None:
        # 1. Valid regular transaction journal
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sys_icons, user_icons, stamp = self._build_initial_overlay(tmp_path)
            tx = user_icons / ".helysium-papirus-tx.json"
            tx.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "state": "moving_old",
                        "staging": ".helysium-papirus-staging-abc",
                        "backup": ".helysium-papirus-backup-abc",
                        "expectedStamp": stamp,
                        "variants": ["Papirus", "Papirus-Dark", "Papirus-Light"],
                        "hadExisting": ["Papirus", "Papirus-Dark", "Papirus-Light"],
                    }
                ),
                encoding="utf-8",
            )
            before = _snapshot_tree(user_icons)
            buf = std_io.StringIO()
            with redirect_stdout(buf):
                self.assertFalse(theme.ensure_papirus_user_overlay(user_icons, sys_icons))
            self.assertIn("HelysIum-lib", buf.getvalue())
            self.assertEqual(_snapshot_tree(user_icons), before)

        # 2. Symlinked transaction journal
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sys_icons, user_icons, _ = self._build_initial_overlay(tmp_path)
            target = tmp_path / "outside.json"
            target.write_text("{}", encoding="utf-8")
            (user_icons / ".helysium-papirus-tx.json").symlink_to(target)
            before = _snapshot_tree(user_icons)
            buf = std_io.StringIO()
            with redirect_stdout(buf):
                self.assertFalse(theme.ensure_papirus_user_overlay(user_icons, sys_icons))
            self.assertIn("HelysIum-lib", buf.getvalue())
            self.assertEqual(_snapshot_tree(user_icons), before)
            self.assertEqual(target.read_text(encoding="utf-8"), "{}")

        # 3. Transaction journal replaced by a directory
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sys_icons, user_icons, _ = self._build_initial_overlay(tmp_path)
            (user_icons / ".helysium-papirus-tx.json").mkdir()
            (user_icons / ".helysium-papirus-tx.json" / "keep").write_text("x", encoding="utf-8")
            before = _snapshot_tree(user_icons)
            buf = std_io.StringIO()
            with redirect_stdout(buf):
                self.assertFalse(theme.ensure_papirus_user_overlay(user_icons, sys_icons))
            self.assertIn("HelysIum-lib", buf.getvalue())
            self.assertEqual(_snapshot_tree(user_icons), before)

    def test_refuses_all_four_interrupted_lib_publication_states_without_modification(self) -> None:
        import shutil

        # Simulate exact disk states left by HelysIum-lib at all 4 crash points:
        # (a) after moving 1st old variant, (b) after moving all 3 old variants,
        # (c) after publishing 1st new variant, (d) after publishing 2nd new variant.
        for scenario in ("after_move_old_1", "after_move_old_all", "after_publish_new_1", "after_publish_new_2"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                sys_icons, user_icons, stamp = self._build_initial_overlay(tmp_path)

                backup = user_icons / ".helysium-papirus-backup-test01"
                staging = user_icons / ".helysium-papirus-staging-test01"
                backup.mkdir()
                staging.mkdir()
                # Prepare staged new variants
                for v in ("Papirus", "Papirus-Dark", "Papirus-Light"):
                    shutil.copytree(user_icons / v, staging / v, symlinks=True)

                if scenario == "after_move_old_1":
                    shutil.move(str(user_icons / "Papirus"), str(backup / "Papirus"))
                    tx_state = "moving_old"
                elif scenario == "after_move_old_all":
                    for v in ("Papirus", "Papirus-Dark", "Papirus-Light"):
                        shutil.move(str(user_icons / v), str(backup / v))
                    tx_state = "moving_old"
                elif scenario == "after_publish_new_1":
                    for v in ("Papirus", "Papirus-Dark", "Papirus-Light"):
                        shutil.move(str(user_icons / v), str(backup / v))
                    shutil.move(str(staging / "Papirus"), str(user_icons / "Papirus"))
                    tx_state = "publishing_new"
                else:  # after_publish_new_2
                    for v in ("Papirus", "Papirus-Dark", "Papirus-Light"):
                        shutil.move(str(user_icons / v), str(backup / v))
                    shutil.move(str(staging / "Papirus"), str(user_icons / "Papirus"))
                    shutil.move(str(staging / "Papirus-Dark"), str(user_icons / "Papirus-Dark"))
                    tx_state = "publishing_new"

                (user_icons / ".helysium-papirus-tx.json").write_text(
                    json.dumps(
                        {
                            "version": 1,
                            "state": tx_state,
                            "staging": staging.name,
                            "backup": backup.name,
                            "expectedStamp": stamp,
                            "variants": ["Papirus", "Papirus-Dark", "Papirus-Light"],
                            "hadExisting": ["Papirus", "Papirus-Dark", "Papirus-Light"],
                        }
                    ),
                    encoding="utf-8",
                )

                before = _snapshot_tree(user_icons)
                buf = std_io.StringIO()
                with redirect_stdout(buf):
                    self.assertFalse(theme.ensure_papirus_user_overlay(user_icons, sys_icons))
                self.assertIn("HelysIum-lib", buf.getvalue())
                self.assertEqual(_snapshot_tree(user_icons), before)

    def test_three_variant_coherence_missing_variant_inconsistent_stamp_and_custom_overlay(self) -> None:
        import shutil

        # 8. Three variants present with coherent stamps -> accepted
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sys_icons, user_icons, _ = self._build_initial_overlay(tmp_path)
            before = _snapshot_tree(user_icons)
            self.assertTrue(theme.ensure_papirus_user_overlay(user_icons, sys_icons))
            self.assertEqual(_snapshot_tree(user_icons), before)

        # 9. One variant missing (no journal) -> refused without destroying existing variants
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sys_icons, user_icons, _ = self._build_initial_overlay(tmp_path)
            shutil.rmtree(user_icons / "Papirus-Light")
            before = _snapshot_tree(user_icons)
            with redirect_stdout(std_io.StringIO()):
                self.assertFalse(theme.ensure_papirus_user_overlay(user_icons, sys_icons))
            self.assertEqual(_snapshot_tree(user_icons), before)

        # 10. Inconsistent stamp across variants -> refused without modifying existing files
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sys_icons, user_icons, _ = self._build_initial_overlay(tmp_path)
            (user_icons / "Papirus-Dark" / ".helysium-overlay-stamp").write_text("999:999:999\n", encoding="utf-8")
            before = _snapshot_tree(user_icons)
            with redirect_stdout(std_io.StringIO()):
                self.assertFalse(theme.ensure_papirus_user_overlay(user_icons, sys_icons))
            self.assertEqual(_snapshot_tree(user_icons), before)

        # 11. Unrecognized user overlay (missing stamp on one or all variants) -> refused without modifying files
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sys_icons, user_icons, _ = self._build_initial_overlay(tmp_path)
            (user_icons / "Papirus-Light" / ".helysium-overlay-stamp").unlink()
            (user_icons / "Papirus-Light" / "custom-user.svg").write_text("<svg>mine</svg>", encoding="utf-8")
            before = _snapshot_tree(user_icons)
            self.assertFalse(theme.ensure_papirus_user_overlay(user_icons, sys_icons))
            self.assertEqual(_snapshot_tree(user_icons), before)


class TestHelysIumPathsAndVersion(unittest.TestCase):
    def test_helysium_media_dir_env_vars(self) -> None:
        import importlib
        import os
        from helysium.utils import paths

        with mock.patch.dict(
            os.environ,
            {
                "HELYSIUM_WALLPAPERS_DIR": "/tmp/helysium-walls",
                "HELYSIUM_SCREENSHOTS_DIR": "/tmp/helysium-shots",
                "HELYSIUM_RECORDINGS_DIR": "/tmp/helysium-recs",
            },
            clear=False,
        ):
            reloaded = importlib.reload(paths)
            self.assertEqual(str(reloaded.wallpapers_dir), "/tmp/helysium-walls")
            self.assertEqual(str(reloaded.screenshots_dir), "/tmp/helysium-shots")
            self.assertEqual(str(reloaded.recordings_dir), "/tmp/helysium-recs")
        importlib.reload(paths)

    def test_version_runs_cleanly(self) -> None:
        from helysium.utils import version

        out = std_io.StringIO()
        with (
            mock.patch.object(version, "print_packages"),
            mock.patch.object(version, "print_dots_version"),
            mock.patch.object(version, "_print_shell_version"),
            mock.patch.object(version, "_print_quickshell_version"),
            mock.patch.object(version, "config_dir", Path("/nonexistent/helysium-cfg")),
            redirect_stdout(out),
        ):
            version.print_version()


class TestZshenvBackupAndDeploy(unittest.TestCase):
    def _make_install_env(self, tmp: Path):
        fake_home = tmp / "home"
        fake_state = tmp / "state" / "helysium"
        fake_dots = tmp / "dots"
        fake_home.mkdir(parents=True)
        fake_state.mkdir(parents=True)
        (fake_dots / "zsh").mkdir(parents=True)
        (fake_dots / "other").mkdir(parents=True)
        (fake_dots / "zsh" / "zshenv").write_text("# helysium zshenv\nexport ZDOTDIR=\"$HOME/.config/zsh\"\n", encoding="utf-8")
        (fake_dots / "other" / "app.conf").write_text("theme=helysium\n", encoding="utf-8")
        return fake_home, fake_state, fake_dots

    def _run_deploy(self, fake_home: Path, fake_state: Path, fake_dots: Path, entries, confirm_return: bool = False):
        import helysium.subcommands.install as inst_mod
        import helysium.utils.dots.deployer as dep_mod
        from argparse import Namespace

        class _FakeEntry:
            def __init__(self, src_rel: str, dest_path: Path):
                self.src = src_rel
                self.dest = str(dest_path)
                self._dest = dest_path

            def expanded_src(self) -> Path:
                return Path(self.src)

            def expanded_dests(self) -> list[Path]:
                return [self._dest]

        class _FakeSource:
            def working_path(self, rel: Path) -> Path:
                return fake_dots / rel

        class _FakeManifest:
            def enabled_entries(self):
                return [_FakeEntry(s, d) for s, d in entries]

        cmd = inst_mod.Command(Namespace())
        with (
            mock.patch.object(Path, "home", return_value=fake_home),
            mock.patch.object(inst_mod, "c_state_dir", fake_state),
            mock.patch.object(dep_mod, "dots_dir", fake_dots),
            mock.patch.object(inst_mod, "confirm", return_value=confirm_return),
        ):
            return cmd.deploy_configs(_FakeSource(), _FakeManifest())

    def test_zshenv_absent_creates_no_backup_and_deploys(self) -> None:
        with tempfile.TemporaryDirectory(prefix="helysium-zshenv-test-") as td:
            fake_home, fake_state, fake_dots = self._make_install_env(Path(td))
            dest_zshenv = fake_home / ".zshenv"
            dest_other = fake_home / ".config" / "app.conf"

            deployed = self._run_deploy(
                fake_home,
                fake_state,
                fake_dots,
                [("zsh/zshenv", dest_zshenv), ("other/app.conf", dest_other)],
            )
            self.assertFalse((fake_state / "backups" / "zshenv.bak").exists())
            self.assertIn("helysium zshenv", dest_zshenv.read_text(encoding="utf-8"))
            self.assertEqual(dest_other.read_text(encoding="utf-8"), "theme=helysium\n")
            self.assertIn(str(dest_zshenv), deployed)
            self.assertIn(str(dest_other), deployed)

    def test_zshenv_existing_backed_up_preserving_content_and_mode(self) -> None:
        with tempfile.TemporaryDirectory(prefix="helysium-zshenv-test-") as td:
            fake_home, fake_state, fake_dots = self._make_install_env(Path(td))
            dest_zshenv = fake_home / ".zshenv"
            dest_other = fake_home / ".config" / "app.conf"
            original_content = "# personal zsh config\nexport MY_CUSTOM=1\n"
            dest_zshenv.write_text(original_content, encoding="utf-8")
            dest_zshenv.chmod(0o600)

            deployed = self._run_deploy(
                fake_home,
                fake_state,
                fake_dots,
                [("zsh/zshenv", dest_zshenv), ("other/app.conf", dest_other)],
            )
            backup = fake_state / "backups" / "zshenv.bak"
            self.assertTrue(backup.is_file())
            self.assertEqual(backup.read_text(encoding="utf-8"), original_content)
            self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
            self.assertIn("helysium zshenv", dest_zshenv.read_text(encoding="utf-8"))
            self.assertEqual(dest_other.read_text(encoding="utf-8"), "theme=helysium\n")
            self.assertIn(str(dest_zshenv), deployed)

    def test_existing_backup_refused_preserves_both_backup_and_zshenv(self) -> None:
        with tempfile.TemporaryDirectory(prefix="helysium-zshenv-test-") as td:
            fake_home, fake_state, fake_dots = self._make_install_env(Path(td))
            dest_zshenv = fake_home / ".zshenv"
            dest_other = fake_home / ".config" / "app.conf"
            dest_zshenv.write_text("# current personal\n", encoding="utf-8")
            backup = fake_state / "backups" / "zshenv.bak"
            backup.parent.mkdir(parents=True, exist_ok=True)
            backup.write_text("# older backup\n", encoding="utf-8")

            deployed = self._run_deploy(
                fake_home,
                fake_state,
                fake_dots,
                [("zsh/zshenv", dest_zshenv), ("other/app.conf", dest_other)],
                confirm_return=False,
            )
            self.assertEqual(backup.read_text(encoding="utf-8"), "# older backup\n")
            self.assertEqual(dest_zshenv.read_text(encoding="utf-8"), "# current personal\n")
            self.assertNotIn(str(dest_zshenv), deployed)
            # Other configs remain unaffected and deployed cleanly
            self.assertEqual(dest_other.read_text(encoding="utf-8"), "theme=helysium\n")
            self.assertIn(str(dest_other), deployed)

    def test_existing_backup_confirmed_overwrites_backup_and_deploys(self) -> None:
        with tempfile.TemporaryDirectory(prefix="helysium-zshenv-test-") as td:
            fake_home, fake_state, fake_dots = self._make_install_env(Path(td))
            dest_zshenv = fake_home / ".zshenv"
            dest_zshenv.write_text("# latest personal\n", encoding="utf-8")
            backup = fake_state / "backups" / "zshenv.bak"
            backup.parent.mkdir(parents=True, exist_ok=True)
            backup.write_text("# older backup\n", encoding="utf-8")

            deployed = self._run_deploy(
                fake_home,
                fake_state,
                fake_dots,
                [("zsh/zshenv", dest_zshenv)],
                confirm_return=True,
            )
            self.assertEqual(backup.read_text(encoding="utf-8"), "# latest personal\n")
            self.assertIn("helysium zshenv", dest_zshenv.read_text(encoding="utf-8"))
            self.assertIn(str(dest_zshenv), deployed)

    def test_backup_failure_aborts_zshenv_deploy_without_modifying_original(self) -> None:
        with tempfile.TemporaryDirectory(prefix="helysium-zshenv-test-") as td:
            fake_home, fake_state, fake_dots = self._make_install_env(Path(td))
            dest_zshenv = fake_home / ".zshenv"
            dest_zshenv.write_text("# must stay intact\n", encoding="utf-8")

            with mock.patch("helysium.utils.dots.deployer.shutil.copy2", side_effect=OSError("disk full")):
                deployed = self._run_deploy(
                    fake_home,
                    fake_state,
                    fake_dots,
                    [("zsh/zshenv", dest_zshenv)],
                )
            self.assertEqual(dest_zshenv.read_text(encoding="utf-8"), "# must stay intact\n")
            self.assertNotIn(str(dest_zshenv), deployed)
            self.assertFalse((fake_state / "backups" / "zshenv.bak").exists())
            self.assertEqual(list((fake_state / "backups").glob(".zshenv-bak-*")), [])

    def test_interruption_after_backup_keeps_backup_intact(self) -> None:
        with tempfile.TemporaryDirectory(prefix="helysium-zshenv-test-") as td:
            fake_home, fake_state, fake_dots = self._make_install_env(Path(td))
            dest_zshenv = fake_home / ".zshenv"
            dest_zshenv.write_text("# before interruption\n", encoding="utf-8")

            with (
                mock.patch("helysium.utils.dots.deployer.Deployer.place", side_effect=RuntimeError("interrupted")),
                self.assertRaises(RuntimeError),
            ):
                self._run_deploy(
                    fake_home,
                    fake_state,
                    fake_dots,
                    [("zsh/zshenv", dest_zshenv)],
                )
            backup = fake_state / "backups" / "zshenv.bak"
            self.assertTrue(backup.is_file())
            self.assertEqual(backup.read_text(encoding="utf-8"), "# before interruption\n")
            self.assertEqual(dest_zshenv.read_text(encoding="utf-8"), "# before interruption\n")


class TestBackupAndStateHardening(unittest.TestCase):
    def _make_config_tree(self, tmp: Path) -> tuple[Path, Path]:
        cfg = tmp / ".config"
        bak = tmp / ".config.bak"
        (cfg / "app").mkdir(parents=True)
        secret = cfg / "app" / "secret.conf"
        secret.write_text("token=keep\n", encoding="utf-8")
        secret.chmod(0o600)
        (cfg / "app" / "link.conf").symlink_to("secret.conf")
        return cfg, bak

    def test_initial_backup_preserves_symlinks_and_permissions(self) -> None:
        import helysium.subcommands.install as inst_mod
        from argparse import Namespace

        with tempfile.TemporaryDirectory(prefix="helysium-bak-test-") as td:
            tmp = Path(td)
            cfg, bak = self._make_config_tree(tmp)
            cmd = inst_mod.Command(Namespace())
            with (
                mock.patch.object(inst_mod, "config_dir", cfg),
                mock.patch.object(inst_mod, "config_backup_dir", bak),
                mock.patch.object(inst_mod, "confirm", return_value=True),
            ):
                cmd.create_backup()

            self.assertTrue(bak.is_dir())
            self.assertEqual((bak / "app" / "secret.conf").read_text(encoding="utf-8"), "token=keep\n")
            self.assertEqual((bak / "app" / "secret.conf").stat().st_mode & 0o777, 0o600)
            self.assertTrue((bak / "app" / "link.conf").is_symlink())
            self.assertEqual(str((bak / "app" / "link.conf").readlink()), "secret.conf")
            self.assertEqual(list(tmp.glob(".*.tmp-*")), [])
            self.assertEqual(list(tmp.glob(".*.old-*")), [])

    def test_replace_existing_backup_succeeds_cleanly(self) -> None:
        import helysium.subcommands.install as inst_mod
        from argparse import Namespace

        with tempfile.TemporaryDirectory(prefix="helysium-bak-test-") as td:
            tmp = Path(td)
            cfg, bak = self._make_config_tree(tmp)
            bak.mkdir()
            (bak / "stale.txt").write_text("old\n", encoding="utf-8")

            cmd = inst_mod.Command(Namespace())
            with (
                mock.patch.object(inst_mod, "config_dir", cfg),
                mock.patch.object(inst_mod, "config_backup_dir", bak),
                mock.patch.object(inst_mod, "confirm", return_value=True),
            ):
                cmd.create_backup()

            self.assertFalse((bak / "stale.txt").exists())
            self.assertEqual((bak / "app" / "secret.conf").read_text(encoding="utf-8"), "token=keep\n")
            self.assertEqual(list(tmp.glob(".*.tmp-*")), [])
            self.assertEqual(list(tmp.glob(".*.old-*")), [])

    def test_refused_overwrite_preserves_existing_backup(self) -> None:
        import helysium.subcommands.install as inst_mod
        from argparse import Namespace

        with tempfile.TemporaryDirectory(prefix="helysium-bak-test-") as td:
            tmp = Path(td)
            cfg, bak = self._make_config_tree(tmp)
            bak.mkdir()
            (bak / "keep.txt").write_text("precious\n", encoding="utf-8")

            cmd = inst_mod.Command(Namespace())
            with (
                mock.patch.object(inst_mod, "config_dir", cfg),
                mock.patch.object(inst_mod, "config_backup_dir", bak),
                mock.patch.object(inst_mod, "confirm", side_effect=[True, False]),
            ):
                cmd.create_backup()

            self.assertEqual((bak / "keep.txt").read_text(encoding="utf-8"), "precious\n")
            self.assertEqual(list(tmp.glob(".*.tmp-*")), [])

    def test_copy_failure_and_interrupt_preserve_old_backup_and_cleanup_staging(self) -> None:
        import helysium.subcommands.install as inst_mod
        from argparse import Namespace

        for exc in (OSError("No space left on device"), KeyboardInterrupt()):
            with tempfile.TemporaryDirectory(prefix="helysium-bak-test-") as td:
                tmp = Path(td)
                cfg, bak = self._make_config_tree(tmp)
                bak.mkdir()
                (bak / "keep.txt").write_text("old-intact\n", encoding="utf-8")

                cmd = inst_mod.Command(Namespace())
                with (
                    mock.patch.object(inst_mod, "config_dir", cfg),
                    mock.patch.object(inst_mod, "config_backup_dir", bak),
                    mock.patch.object(inst_mod, "confirm", return_value=True),
                    mock.patch("helysium.subcommands.install.shutil.copytree", side_effect=exc),
                    self.assertRaises(type(exc)),
                ):
                    cmd.create_backup()

                self.assertEqual((bak / "keep.txt").read_text(encoding="utf-8"), "old-intact\n")
                self.assertEqual(list(tmp.glob(".*.tmp-*")), [])
                self.assertEqual(list(tmp.glob(".*.old-*")), [])

    def test_dots_state_atomic_write_legacy_compat_and_interrupted_install(self) -> None:
        import helysium.subcommands.install as inst_mod
        import helysium.utils.dots.state as state_mod
        from argparse import Namespace

        with tempfile.TemporaryDirectory(prefix="helysium-state-test-") as td:
            tmp = Path(td)
            state_file = tmp / "dots-state.json"

            # Legacy state compatibility (list packages + missing optional keys)
            state_file.write_text(
                json.dumps({"applied_rev": "abc123", "packages": ["kitty", "zsh"]}),
                encoding="utf-8",
            )
            with mock.patch.object(state_mod, "dots_state_path", state_file):
                loaded = state_mod.DotsState.load()
                self.assertEqual(loaded.applied_rev, "abc123")
                self.assertEqual(loaded.packages, {"kitty": "kitty", "zsh": "zsh"})
                self.assertEqual(loaded.deployed_files, {})

                # Atomic write
                loaded.deployed_files = {"/tmp/a": "a"}
                loaded.save()
                reloaded = state_mod.DotsState.load()
                self.assertEqual(reloaded.deployed_files, {"/tmp/a": "a"})

                # Interrupted install persists partial progress with applied_rev=None
                args = Namespace(
                    noconfirm=True,
                    no_hooks=True,
                    no_packages=True,
                    enable_components=None,
                    disable_components=None,
                    aur_helper="paru",
                )
                cmd = inst_mod.Command(args)

                class _FakeManifest:
                    enabled_components = ["zsh"]

                def _partial_deploy(_src, _man, deployed_out=None):
                    assert deployed_out is not None
                    deployed_out["/tmp/fake/.config/zsh/.zshrc"] = "zsh/.zshrc"
                    raise RuntimeError("simulated crash mid-deploy")

                with (
                    mock.patch.object(cmd, "print_greeting"),
                    mock.patch.object(cmd, "create_backup"),
                    mock.patch.object(cmd, "fetch_manifest", return_value=(object(), "deadbeef", _FakeManifest())),
                    mock.patch.object(cmd, "deploy_configs", side_effect=_partial_deploy),
                    self.assertRaises(RuntimeError),
                ):
                    cmd.run()

                interrupted = state_mod.DotsState.load()
                self.assertIsNone(interrupted.applied_rev)
                self.assertEqual(interrupted.enabled_components, ["zsh"])
                self.assertEqual(interrupted.deployed_files, {"/tmp/fake/.config/zsh/.zshrc": "zsh/.zshrc"})


class TestArchInstallerLocalPackageFiltering(unittest.TestCase):
    """Tests for Mission 09.0-G.2: ArchInstaller.install() filtering of satisfied and local HelysIum packages."""

    def setUp(self) -> None:
        io._disable_input = False

    def tearDown(self) -> None:
        io._disable_input = False

    def test_helysium_shell_already_installed_not_sent_to_paru_or_yay(self) -> None:
        for helper in ("paru", "yay"):
            with self.subTest(helper=helper):
                inst = packages.ArchInstaller(helper, noconfirm=False)
                # pacman -T returns 127 with only darkly-bin missing (helysium-shell and git are satisfied)
                deptest_res = subprocess.CompletedProcess(["pacman", "-T"], 127, stdout="darkly-bin\n", stderr="")
                helper_ok = subprocess.CompletedProcess([], 0)

                def _fake_run(cmd, **_kwargs):
                    if cmd[:2] == ["pacman", "-T"]:
                        return deptest_res
                    return helper_ok

                with (
                    mock.patch("subprocess.run", side_effect=_fake_run) as run_mock,
                    mock.patch.object(packages, "confirm", return_value=True) as confirm_mock,
                    mock.patch.object(inst, "query", side_effect=lambda p: (p, "1.0.0-1")),
                ):
                    resolved = inst.install(["helysium-shell", "git", "darkly-bin"])

                self.assertEqual(resolved, ["helysium-shell", "git", "darkly-bin"])
                confirm_mock.assert_called_once()
                self.assertNotIn("helysium-shell", confirm_mock.call_args.args[0])
                self.assertNotIn("git", confirm_mock.call_args.args[0])
                self.assertIn("darkly-bin", confirm_mock.call_args.args[0])

                cmds = [c.args[0] for c in run_mock.call_args_list]
                self.assertEqual(cmds[0], ["pacman", "-T", "helysium-shell", "git", "darkly-bin"])
                self.assertEqual(cmds[1], [helper, "-S", "--needed", "darkly-bin"])
                self.assertEqual(cmds[2], [helper, "-D", "--asexplicit", "darkly-bin"])

    def test_helysium_shell_missing_raises_explicit_error_without_calling_aur_helper(self) -> None:
        for helper in ("paru", "yay"):
            with self.subTest(helper=helper):
                inst = packages.ArchInstaller(helper, noconfirm=False)
                deptest_res = subprocess.CompletedProcess(
                    ["pacman", "-T"], 127, stdout="helysium-shell\ndarkly-bin\n", stderr=""
                )
                with (
                    mock.patch("subprocess.run", return_value=deptest_res) as run_mock,
                    mock.patch.object(packages, "confirm") as confirm_mock,
                ):
                    with self.assertRaises(packages.PackageError) as ctx:
                        inst.install(["helysium-shell", "darkly-bin"])

                self.assertIn("helysium-shell", str(ctx.exception))
                self.assertIn("PKGBUILD", str(ctx.exception))
                confirm_mock.assert_not_called()
                # Only pacman -T was called; helper was never invoked
                self.assertEqual(run_mock.call_count, 1)
                self.assertEqual(run_mock.call_args.args[0][:2], ["pacman", "-T"])

    def test_all_official_and_local_packages_already_installed_skips_helper_completely(self) -> None:
        inst = packages.ArchInstaller("paru", noconfirm=False)
        deptest_ok = subprocess.CompletedProcess(["pacman", "-T"], 0, stdout="", stderr="")
        with (
            mock.patch("subprocess.run", return_value=deptest_ok) as run_mock,
            mock.patch.object(packages, "confirm") as confirm_mock,
            mock.patch.object(inst, "query", side_effect=lambda p: (p, "1.0.0-1")),
        ):
            resolved = inst.install(["helysium-shell", "git", "kitty"])

        self.assertEqual(resolved, ["helysium-shell", "git", "kitty"])
        confirm_mock.assert_not_called()
        # Only pacman -T called; no paru -S and no paru -D
        self.assertEqual(run_mock.call_count, 1)
        self.assertEqual(run_mock.call_args.args[0], ["pacman", "-T", "helysium-shell", "git", "kitty"])

    def test_non_local_list_preserves_historical_behavior_and_deduplicates(self) -> None:
        inst = packages.ArchInstaller("yay", noconfirm=False)
        deptest_res = subprocess.CompletedProcess(
            ["pacman", "-T"], 127, stdout="kitty\ndarkly-bin\n", stderr=""
        )

        def _fake_run(cmd, **_kwargs):
            if cmd[:2] == ["pacman", "-T"]:
                return deptest_res
            return subprocess.CompletedProcess(cmd, 0)

        with (
            mock.patch("subprocess.run", side_effect=_fake_run) as run_mock,
            mock.patch.object(packages, "confirm", return_value=True),
            mock.patch.object(inst, "query", side_effect=lambda p: (p, "1.0.0-1")),
        ):
            # Includes duplicate "darkly-bin" and already-installed "git"
            resolved = inst.install(["git", "kitty", "darkly-bin", "darkly-bin"])

        self.assertEqual(resolved, ["git", "kitty", "darkly-bin", "darkly-bin"])
        cmds = [c.args[0] for c in run_mock.call_args_list]
        self.assertEqual(cmds[0], ["pacman", "-T", "git", "kitty", "darkly-bin"])
        self.assertEqual(cmds[1], ["yay", "-S", "--needed", "kitty", "darkly-bin"])
        self.assertEqual(cmds[2], ["yay", "-D", "--asexplicit", "kitty", "darkly-bin"])

    def test_pacman_deptest_failure_raises_package_error_without_false_success(self) -> None:
        inst = packages.ArchInstaller("paru", noconfirm=False)
        for side_effect in (
            subprocess.CompletedProcess(["pacman", "-T"], 2, stdout="", stderr="unable to lock database"),
            FileNotFoundError("pacman"),
        ):
            with self.subTest(side_effect=type(side_effect).__name__):
                with (
                    mock.patch("subprocess.run", side_effect=[side_effect]) as run_mock,
                    mock.patch.object(packages, "confirm") as confirm_mock,
                ):
                    with self.assertRaises(packages.PackageError):
                        inst.install(["helysium-shell", "git"])
                confirm_mock.assert_not_called()
                self.assertEqual(run_mock.call_count, 1)

    def test_install_command_aborts_cleanly_on_declined_missing_aur_package(self) -> None:
        from helysium.utils.dots import state as state_mod

        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "dots-state.json"
            args = Namespace(
                aur_helper="paru",
                enable_components=None,
                disable_components=None,
                no_packages=False,
                no_hooks=False,
                noconfirm=False,
            )
            cmd = install_cmd.Command(args)

            class _FakeManifest:
                enabled_components = ["qt"]

                def enabled_packages(self):
                    return ["helysium-shell", "darkly-bin"]

                def enabled_local_packages(self):
                    return []

            inst = packages.ArchInstaller("paru", noconfirm=False)
            deptest_res = subprocess.CompletedProcess(["pacman", "-T"], 127, stdout="darkly-bin\n", stderr="")

            with (
                mock.patch.object(state_mod, "dots_state_path", state_file),
                mock.patch.object(cmd, "print_greeting"),
                mock.patch.object(cmd, "create_backup"),
                mock.patch.object(cmd, "fetch_manifest", return_value=(object(), "abc1234", _FakeManifest())),
                mock.patch.object(packages.PackageInstaller, "get", return_value=inst),
                mock.patch("subprocess.run", return_value=deptest_res) as run_mock,
                mock.patch.object(packages, "confirm", return_value=False),
                mock.patch.object(cmd, "deploy_configs") as deploy_mock,
                mock.patch.object(install_cmd, "run_hooks") as hooks_mock,
                redirect_stdout(std_io.StringIO()),
            ):
                with self.assertRaises(SystemExit) as exit_ctx:
                    cmd.run()

            self.assertEqual(exit_ctx.exception.code, 1)
            deploy_mock.assert_not_called()
            hooks_mock.assert_not_called()
            self.assertFalse(state_file.exists())
            # Only pacman -T was called; paru was never invoked
            self.assertEqual(run_mock.call_count, 1)
            self.assertEqual(run_mock.call_args.args[0][:2], ["pacman", "-T"])

    def test_update_command_preserves_state_on_declined_package_install(self) -> None:
        args = Namespace(aur_helper="paru", noconfirm=False, packages=True, no_packages=False)
        cmd = update_cmd.Command(args)
        inst = packages.ArchInstaller("paru", noconfirm=False)
        current = {"git": "git"}
        desired = ["git", "darkly-bin"]
        deptest_res = subprocess.CompletedProcess(["pacman", "-T"], 127, stdout="darkly-bin\n", stderr="")

        with (
            mock.patch("subprocess.run", return_value=deptest_res) as run_mock,
            mock.patch.object(packages, "confirm", return_value=False),
            redirect_stdout(std_io.StringIO()),
        ):
            updated = cmd.sync_packages(inst, current, desired)

        self.assertEqual(updated, {"git": "git"})
        self.assertEqual(run_mock.call_count, 1)

    def test_versioned_local_package_parsing_absent_and_satisfied(self) -> None:
        # Parsing helper checks (including no false positive on prefix-similar names)
        self.assertEqual(packages.parse_dep_pkgname("helysium-shell"), "helysium-shell")
        self.assertEqual(packages.parse_dep_pkgname("helysium-shell>=0.2.0"), "helysium-shell")
        self.assertEqual(packages.parse_dep_pkgname("helysium-cli>=0.1.0"), "helysium-cli")
        self.assertEqual(packages.parse_dep_pkgname("helysium-shell=0.1.0-1"), "helysium-shell")
        self.assertEqual(packages.parse_dep_pkgname("helysium-shell-extra>=1.0"), "helysium-shell-extra")
        self.assertNotIn(packages.parse_dep_pkgname("helysium-shell-extra>=1.0"), packages.LOCAL_ONLY_PACKAGES)

        # Absent versioned local packages must raise PackageError before paru/yay
        for spec in ("helysium-shell>=0.2.0", "helysium-cli>=0.1.0"):
            with self.subTest(absent_spec=spec):
                inst = packages.ArchInstaller("paru", noconfirm=False)
                deptest_res = subprocess.CompletedProcess(["pacman", "-T"], 127, stdout=f"{spec}\n", stderr="")
                with (
                    mock.patch("subprocess.run", return_value=deptest_res) as run_mock,
                    mock.patch.object(packages, "confirm") as confirm_mock,
                ):
                    with self.assertRaises(packages.PackageError) as ctx:
                        inst.install([spec])
                self.assertIn(spec, str(ctx.exception))
                confirm_mock.assert_not_called()
                self.assertEqual(run_mock.call_count, 1)

        # Satisfied versioned local package proceeds normally without calling paru/yay
        inst = packages.ArchInstaller("paru", noconfirm=False)
        deptest_ok = subprocess.CompletedProcess(["pacman", "-T"], 0, stdout="", stderr="")
        with (
            mock.patch("subprocess.run", return_value=deptest_ok) as run_mock,
            mock.patch.object(packages, "confirm") as confirm_mock,
            mock.patch.object(inst, "query", return_value=("helysium-shell", "0.1.0-1")),
        ):
            resolved = inst.install(["helysium-shell>=0.1.0"])
        self.assertEqual(resolved, ["helysium-shell"])
        confirm_mock.assert_not_called()
        self.assertEqual(run_mock.call_count, 1)

    def test_helper_install_failure_raises_package_error_without_asexplicit(self) -> None:
        for helper in ("paru", "yay"):
            with self.subTest(helper=helper):
                inst = packages.ArchInstaller(helper, noconfirm=False)
                deptest_res = subprocess.CompletedProcess(["pacman", "-T"], 127, stdout="darkly-bin\n", stderr="")

                def _fake_run(cmd, **_kwargs):
                    if cmd[:2] == ["pacman", "-T"]:
                        return deptest_res
                    raise subprocess.CalledProcessError(1, cmd)

                with (
                    mock.patch("subprocess.run", side_effect=_fake_run) as run_mock,
                    mock.patch.object(packages, "confirm", return_value=True),
                ):
                    with self.assertRaises(packages.PackageError):
                        inst.install(["darkly-bin"])

                cmds = [c.args[0] for c in run_mock.call_args_list]
                self.assertEqual(len(cmds), 2)
                self.assertEqual(cmds[0], ["pacman", "-T", "darkly-bin"])
                self.assertEqual(cmds[1], [helper, "-S", "--needed", "darkly-bin"])
                self.assertFalse(any("-D" in c for c in cmds))

    def test_deptest_satisfied_but_query_fails_raises_package_error(self) -> None:
        inst = packages.ArchInstaller("paru", noconfirm=False)
        deptest_ok = subprocess.CompletedProcess(["pacman", "-T"], 0, stdout="", stderr="")
        with (
            mock.patch("subprocess.run", return_value=deptest_ok),
            mock.patch.object(inst, "query", return_value=None),
        ):
            with self.assertRaises(packages.PackageError) as ctx:
                inst.install(["ghost-pkg"])
        self.assertIn("ghost-pkg", str(ctx.exception))

    def test_virtual_dependency_already_satisfied_and_empty_list(self) -> None:
        inst = packages.ArchInstaller("paru", noconfirm=False)

        # Empty list: 0 system calls
        with mock.patch("subprocess.run") as run_mock, mock.patch.object(packages, "confirm") as confirm_mock:
            self.assertEqual(inst.install([]), [])
            run_mock.assert_not_called()
            confirm_mock.assert_not_called()

        # Virtual dependency 'awk' satisfied by installed 'gawk'
        deptest_ok = subprocess.CompletedProcess(["pacman", "-T"], 0, stdout="", stderr="")
        with (
            mock.patch("subprocess.run", return_value=deptest_ok) as run_mock,
            mock.patch.object(packages, "confirm") as confirm_mock,
            mock.patch.object(inst, "query", return_value=("gawk", "5.4.1-1")),
        ):
            self.assertEqual(inst.install(["awk"]), ["gawk"])
        confirm_mock.assert_not_called()
        self.assertEqual(run_mock.call_count, 1)


if __name__ == "__main__":
    unittest.main()
