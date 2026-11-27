import os
import shutil
import signal
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALL_SH = REPO_ROOT / "install.sh"
SAMPLE_SRCINFO = "pkgbase = helysium-cli\n\tpkgver = 0.1.0\n\tpkgrel = 1\n\npkgname = helysium-cli\n"


def _write_exec(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


class TestInstallSh(unittest.TestCase):
    def _stage_isolated_repo(self, tmp: Path) -> tuple[Path, Path]:
        repo_copy = tmp / "repo"
        pkg_dir = repo_copy / "packaging" / "arch"
        pkg_dir.mkdir(parents=True)
        shutil.copy2(INSTALL_SH, repo_copy / "install.sh")
        shutil.copy2(REPO_ROOT / "packaging" / "arch" / "PKGBUILD", pkg_dir / "PKGBUILD")
        return repo_copy / "install.sh", pkg_dir

    def _make_fake_env(
        self,
        tmp: Path,
        *,
        include_bins: tuple[str, ...] = ("pacman", "sudo", "git", "makepkg"),
        base_devel_installed: bool = True,
        yay_rc: int = 0,
        yay_stderr: str = "",
        yay_extra_script: str = "",
        paru_rc: int = 0,
        git_clone_rc: int = 0,
        makepkg_rc: int = 0,
        printsrcinfo_rc: int = 0,
        printsrcinfo_out: str = SAMPLE_SRCINFO,
        os_release_content: str = 'ID=arch\nPRETTY_NAME="Arch Linux"\n',
    ) -> tuple[dict[str, str], Path]:
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        log_file = tmp / "calls.log"
        log_file.write_text("", encoding="utf-8")

        os_release = tmp / "os-release"
        os_release.write_text(os_release_content, encoding="utf-8")
        srcinfo_fixture = tmp / "srcinfo.fixture"
        srcinfo_fixture.write_text(printsrcinfo_out, encoding="utf-8")

        # Always provide minimal coreutils symlinks/wrappers needed by install.sh
        for util in (
            "bash",
            "grep",
            "head",
            "cut",
            "tr",
            "rm",
            "mktemp",
            "dirname",
            "basename",
            "mkdir",
            "cat",
            "chmod",
            "cmp",
            "cp",
            "id",
            "sleep",
        ):
            real = subprocess.check_output(["which", util], text=True).strip()
            (bin_dir / util).symlink_to(real)

        if "pacman" in include_bins:
            bd_rc = 0 if base_devel_installed else 1
            _write_exec(
                bin_dir / "pacman",
                f"""#!/usr/bin/env bash
echo "pacman $*" >> "{log_file}"
if [[ "$1" == "-Qq" && "$2" == "base-devel" ]]; then
    exit {bd_rc}
fi
exit 0
""",
            )

        if "sudo" in include_bins:
            _write_exec(
                bin_dir / "sudo",
                f"""#!/usr/bin/env bash
echo "sudo $*" >> "{log_file}"
exit 0
""",
            )

        if "git" in include_bins:
            _write_exec(
                bin_dir / "git",
                f"""#!/usr/bin/env bash
echo "git $*" >> "{log_file}"
if [[ "$1" == "clone" ]]; then
    if [[ "{git_clone_rc}" -ne 0 ]]; then
        echo "fatal: simulated git clone error" >&2
        exit {git_clone_rc}
    fi
    target="${{@: -1}}"
    mkdir -p "$target"
fi
exit 0
""",
            )

        if "makepkg" in include_bins:
            _write_exec(
                bin_dir / "makepkg",
                f"""#!/usr/bin/env bash
echo "makepkg $*" >> "{log_file}"
if [[ "$1" == "--printsrcinfo" ]]; then
    if [[ "{printsrcinfo_rc}" -ne 0 ]]; then
        echo "ERROR: simulated printsrcinfo failure" >&2
        exit {printsrcinfo_rc}
    fi
    cat "{srcinfo_fixture}"
    exit 0
fi
if [[ "{makepkg_rc}" -ne 0 ]]; then
    echo "ERROR: simulated makepkg failure" >&2
    exit {makepkg_rc}
fi
# Simulate helper installed into fake bin_dir
helper_name="$(basename "$PWD")"
if [[ "$helper_name" == "yay" || "$helper_name" == "paru" ]]; then
    cat > "{bin_dir}/$helper_name" <<'EOF'
#!/usr/bin/env bash
echo "$0 $*" >> "{log_file}"
test -f .SRCINFO || {{ echo "missing .SRCINFO" >&2; exit 2; }}
exit 0
EOF
    chmod +x "{bin_dir}/$helper_name"
fi
exit 0
""",
            )

        if "yay" in include_bins:
            _write_exec(
                bin_dir / "yay",
                f"""#!/usr/bin/env bash
echo "yay $*" >> "{log_file}"
if [[ -f .SRCINFO ]]; then
    echo "yay_saw_srcinfo=1" >> "{log_file}"
else
    echo "yay_saw_srcinfo=0" >> "{log_file}"
fi
{yay_extra_script}
if [[ -n "{yay_stderr}" ]]; then
    echo "{yay_stderr}" >&2
fi
exit {yay_rc}
""",
            )

        if "paru" in include_bins:
            _write_exec(
                bin_dir / "paru",
                f"""#!/usr/bin/env bash
echo "paru $*" >> "{log_file}"
if [[ -f .SRCINFO ]]; then
    echo "paru_saw_srcinfo=1" >> "{log_file}"
else
    echo "paru_saw_srcinfo=0" >> "{log_file}"
fi
exit {paru_rc}
""",
            )

        env = {
            "PATH": str(bin_dir),
            "HOME": str(tmp / "home"),
            "TMPDIR": str(tmp),
            "HELYSIUM_OS_RELEASE": str(os_release),
        }
        (tmp / "home").mkdir()
        return env, log_file

    def _run_install(
        self,
        env: dict[str, str],
        stdin_text: str = "",
        script_path: Path = INSTALL_SH,
    ) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["/usr/bin/env", "bash", str(script_path)],
            input=stdin_text,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_install_sh_executable_and_no_unsafe_flags(self) -> None:
        st = INSTALL_SH.stat()
        self.assertTrue(bool(st.st_mode & stat.S_IXUSR), "install.sh must be executable")
        text = INSTALL_SH.read_text(encoding="utf-8")
        for forbidden in ("--nodeps", "--skipinteg", "curl ", "wget "):
            self.assertNotIn(forbidden, text)

    def test_refuses_root_execution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env, log_file = self._make_fake_env(Path(tmp))
            env["HELYSIUM_TEST_EUID"] = "0"
            r = self._run_install(env)
            self.assertEqual(r.returncode, 1)
            self.assertIn("Do not run install.sh as root", r.stderr)
            self.assertEqual(log_file.read_text(encoding="utf-8"), "")

    def test_yay_already_installed_runs_yay_Bi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env, log_file = self._make_fake_env(Path(tmp), include_bins=("pacman", "sudo", "git", "makepkg", "yay"))
            r = self._run_install(env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Detected AUR helper: yay", r.stdout)
            self.assertIn("built and installed successfully using yay", r.stdout)
            self.assertIn("yay -Bi .", log_file.read_text(encoding="utf-8"))

    def test_paru_already_installed_runs_paru_Bi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env, log_file = self._make_fake_env(Path(tmp), include_bins=("pacman", "sudo", "git", "makepkg", "paru"))
            r = self._run_install(env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Detected AUR helper: paru", r.stdout)
            self.assertIn("paru -Bi .", log_file.read_text(encoding="utf-8"))

    def test_both_helpers_installed_user_chooses_paru(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env, log_file = self._make_fake_env(
                Path(tmp), include_bins=("pacman", "sudo", "git", "makepkg", "yay", "paru")
            )
            r = self._run_install(env, stdin_text="2\n")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Selected AUR helper: paru", r.stdout)
            self.assertIn("paru -Bi .", log_file.read_text(encoding="utf-8"))

    def test_no_helper_choose_yay_bootstraps_and_installs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env, log_file = self._make_fake_env(Path(tmp))
            r = self._run_install(env, stdin_text="1\ny\n")
            self.assertEqual(r.returncode, 0, r.stderr)
            calls = log_file.read_text(encoding="utf-8")
            self.assertIn("git clone --depth=1 https://aur.archlinux.org/yay.git", calls)
            self.assertIn("makepkg -si", calls)
            self.assertIn("yay -Bi .", calls)

    def test_no_helper_choose_paru_bootstraps_and_installs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env, log_file = self._make_fake_env(Path(tmp))
            r = self._run_install(env, stdin_text="2\ny\n")
            self.assertEqual(r.returncode, 0, r.stderr)
            calls = log_file.read_text(encoding="utf-8")
            self.assertIn("git clone --depth=1 https://aur.archlinux.org/paru.git", calls)
            self.assertIn("makepkg -si", calls)
            self.assertIn("paru -Bi .", calls)

    def test_user_cancels_helper_choice_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env, log_file = self._make_fake_env(Path(tmp))
            r = self._run_install(env, stdin_text="q\n")
            self.assertEqual(r.returncode, 0)
            self.assertIn("Installation cancelled", r.stdout)
            self.assertNotIn("git clone", log_file.read_text(encoding="utf-8"))

    def test_missing_prerequisites_declined_exits_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env, log_file = self._make_fake_env(
                Path(tmp), include_bins=("pacman", "sudo", "makepkg"), base_devel_installed=False
            )
            r = self._run_install(env, stdin_text="n\n")
            self.assertEqual(r.returncode, 1)
            self.assertIn("Missing official prerequisites: git base-devel", r.stderr)
            self.assertNotIn("sudo pacman", log_file.read_text(encoding="utf-8"))

    def test_helper_bootstrap_failure_exits_nonzero_and_cleans_tmp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env, _ = self._make_fake_env(Path(tmp), makepkg_rc=1)
            r = self._run_install(env, stdin_text="1\ny\n")
            self.assertEqual(r.returncode, 1)
            self.assertIn("Failed to build or install AUR helper 'yay'", r.stderr)
            self.assertEqual(list(Path(tmp).glob("helysium-aur-helper.*")), [])

    def test_dependency_or_package_build_failure_reports_error_and_never_claims_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script, pkg_dir = self._stage_isolated_repo(tmp_path)
            env, _ = self._make_fake_env(
                tmp_path,
                include_bins=("pacman", "sudo", "git", "makepkg", "yay"),
                yay_rc=1,
                yay_stderr="could not satisfy dependencies: python-materialyoucolor",
            )
            r = self._run_install(env, script_path=script)
            self.assertEqual(r.returncode, 1)
            self.assertIn("Failed to build or install HelysIum-cli", r.stderr)
            self.assertIn("python-materialyoucolor", r.stderr)
            self.assertNotIn("built and installed successfully", r.stdout)
            # Temporary .SRCINFO must be cleaned up on yay failure
            self.assertFalse((pkg_dir / ".SRCINFO").exists())
            self.assertEqual(list(tmp_path.glob("helysium-srcinfo.*")), [])

    def test_srcinfo_absent_is_generated_temporarily_and_cleaned_up(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script, pkg_dir = self._stage_isolated_repo(tmp_path)
            env, log_file = self._make_fake_env(tmp_path, include_bins=("pacman", "sudo", "git", "makepkg", "yay"))
            r = self._run_install(env, script_path=script)
            self.assertEqual(r.returncode, 0, r.stderr)
            calls = log_file.read_text(encoding="utf-8")
            self.assertIn("makepkg --printsrcinfo", calls)
            self.assertIn("yay_saw_srcinfo=1", calls)
            self.assertFalse((pkg_dir / ".SRCINFO").exists())
            self.assertEqual(list(tmp_path.glob("helysium-srcinfo.*")), [])
            self.assertFalse((REPO_ROOT / "packaging" / "arch" / ".SRCINFO").exists())

    def test_srcinfo_existing_and_identical_is_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script, pkg_dir = self._stage_isolated_repo(tmp_path)
            srcinfo = pkg_dir / ".SRCINFO"
            srcinfo.write_text(SAMPLE_SRCINFO, encoding="utf-8")
            env, log_file = self._make_fake_env(tmp_path, include_bins=("pacman", "sudo", "git", "makepkg", "yay"))
            r = self._run_install(env, script_path=script)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Existing .SRCINFO matches PKGBUILD", r.stdout)
            self.assertIn("yay_saw_srcinfo=1", log_file.read_text(encoding="utf-8"))
            self.assertTrue(srcinfo.is_file())
            self.assertEqual(srcinfo.read_text(encoding="utf-8"), SAMPLE_SRCINFO)

    def test_srcinfo_existing_and_different_aborts_without_modifying_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script, pkg_dir = self._stage_isolated_repo(tmp_path)
            srcinfo = pkg_dir / ".SRCINFO"
            stale = "pkgbase = helysium-cli\n\tpkgver = 0.0.1\n\npkgname = helysium-cli\n"
            srcinfo.write_text(stale, encoding="utf-8")
            env, log_file = self._make_fake_env(tmp_path, include_bins=("pacman", "sudo", "git", "makepkg", "yay"))
            r = self._run_install(env, script_path=script)
            self.assertEqual(r.returncode, 1)
            self.assertIn("differs from 'makepkg --printsrcinfo'", r.stderr)
            self.assertEqual(srcinfo.read_text(encoding="utf-8"), stale)
            self.assertNotIn("yay -Bi .", log_file.read_text(encoding="utf-8"))

    def test_printsrcinfo_failure_aborts_cleanly_without_calling_helper(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script, pkg_dir = self._stage_isolated_repo(tmp_path)
            env, log_file = self._make_fake_env(
                tmp_path,
                include_bins=("pacman", "sudo", "git", "makepkg", "yay"),
                printsrcinfo_rc=1,
            )
            r = self._run_install(env, script_path=script)
            self.assertEqual(r.returncode, 1)
            self.assertIn("Failed to generate .SRCINFO", r.stderr)
            self.assertFalse((pkg_dir / ".SRCINFO").exists())
            self.assertNotIn("yay -Bi .", log_file.read_text(encoding="utf-8"))

    def test_helper_receives_interactive_stdin_prompts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script, pkg_dir = self._stage_isolated_repo(tmp_path)
            answer_file = tmp_path / "helper_answer.txt"
            env, _ = self._make_fake_env(
                tmp_path,
                include_bins=("pacman", "sudo", "git", "makepkg", "yay"),
                yay_extra_script=(
                    'printf "Packages to cleanBuild? "\n'
                    'if ! IFS= read -r ans; then echo "-> EOF" >&2; exit 1; fi\n'
                    f'printf "%s\\n" "$ans" > "{answer_file}"\n'
                ),
            )
            r = self._run_install(env, stdin_text="N\n", script_path=script)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Packages to cleanBuild?", r.stdout)
            self.assertEqual(answer_file.read_text(encoding="utf-8").strip(), "N")
            self.assertFalse((pkg_dir / ".SRCINFO").exists())

    def test_interruption_cleans_temporary_srcinfo_and_preserves_preexisting_srcinfo(self) -> None:
        # Case A: temporary .SRCINFO created by script -> cleaned on process-group SIGINT (Ctrl+C)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script, pkg_dir = self._stage_isolated_repo(tmp_path)
            ready = tmp_path / "ready"
            env, _ = self._make_fake_env(
                tmp_path,
                include_bins=("pacman", "sudo", "git", "makepkg", "yay"),
                yay_extra_script=f'echo 1 > "{ready}"\nexec sleep 10\n',
            )
            proc = subprocess.Popen(
                ["/usr/bin/env", "bash", str(script)],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            for _ in range(50):
                if ready.exists():
                    break
                time.sleep(0.05)
            self.assertTrue(ready.exists(), "yay mock did not start in time")
            self.assertTrue((pkg_dir / ".SRCINFO").is_file())
            os.killpg(proc.pid, signal.SIGINT)
            proc.communicate(timeout=5)
            self.assertFalse((pkg_dir / ".SRCINFO").exists())
            self.assertEqual(list(tmp_path.glob("helysium-srcinfo.*")), [])

        # Case B: preexisting .SRCINFO -> preserved on process-group SIGINT (Ctrl+C)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script, pkg_dir = self._stage_isolated_repo(tmp_path)
            srcinfo = pkg_dir / ".SRCINFO"
            srcinfo.write_text(SAMPLE_SRCINFO, encoding="utf-8")
            ready = tmp_path / "ready"
            env, _ = self._make_fake_env(
                tmp_path,
                include_bins=("pacman", "sudo", "git", "makepkg", "yay"),
                yay_extra_script=f'echo 1 > "{ready}"\nexec sleep 10\n',
            )
            proc = subprocess.Popen(
                ["/usr/bin/env", "bash", str(script)],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            for _ in range(50):
                if ready.exists():
                    break
                time.sleep(0.05)
            self.assertTrue(ready.exists())
            os.killpg(proc.pid, signal.SIGINT)
            proc.communicate(timeout=5)
            self.assertTrue(srcinfo.is_file())
            self.assertEqual(srcinfo.read_text(encoding="utf-8"), SAMPLE_SRCINFO)


if __name__ == "__main__":
    unittest.main()
