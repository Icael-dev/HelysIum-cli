import os
import platform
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
HOST_ARCH = platform.machine()
SAMPLE_SRCINFO = (
    "pkgbase = helysium-cli\n"
    "\tpkgver = 0.1.0\n"
    "\tpkgrel = 1\n"
    "\tdepends = python>=3.13\n"
    "\tdepends = python-pillow\n"
    "\tdepends = python-materialyoucolor\n"
    "\tmakedepends = git\n"
    "\tmakedepends = python-build\n"
    "\toptdepends = grim: screenshot capture\n"
    "\n"
    "pkgname = helysium-cli\n"
)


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
        missing_deps: tuple[str, ...] = ("python-materialyoucolor", "python-build"),
        yay_rc: int = 0,
        yay_stderr: str = "",
        yay_extra_script: str = "",
        paru_rc: int = 0,
        git_clone_rc: int = 0,
        makepkg_helper_rc: int = 0,
        makepkg_pkg_rc: int = 0,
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
        missing_fixture = tmp / "missing_deps.txt"
        missing_fixture.write_text("\n".join(missing_deps) + ("\n" if missing_deps else ""), encoding="utf-8")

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
            "id",
            "uname",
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
if [[ "$1" == "-T" ]]; then
    shift
    found_missing=0
    for req in "$@"; do
        if grep -Fqx -- "$req" "{missing_fixture}"; then
            printf '%s\\n' "$req"
            found_missing=1
        fi
    done
    if (( found_missing == 1 )); then
        exit 127
    fi
    exit 0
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
dir_name="$(basename "$PWD")"
if [[ "$dir_name" == "yay" || "$dir_name" == "paru" ]]; then
    if [[ "{makepkg_helper_rc}" -ne 0 ]]; then
        echo "ERROR: simulated helper makepkg failure" >&2
        exit {makepkg_helper_rc}
    fi
    cat > "{bin_dir}/$dir_name" <<'EOF'
#!/usr/bin/env bash
echo "$(basename "$0") $*" >> "{log_file}"
exit 0
EOF
    chmod +x "{bin_dir}/$dir_name"
    exit 0
fi
if [[ "{makepkg_pkg_rc}" -ne 0 ]]; then
    echo "ERROR: simulated package makepkg failure" >&2
    exit {makepkg_pkg_rc}
fi
exit 0
""",
            )

        if "yay" in include_bins:
            _write_exec(
                bin_dir / "yay",
                f"""#!/usr/bin/env bash
echo "yay $*" >> "{log_file}"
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
        for forbidden in ("--nodeps", "--skipinteg", "curl ", "wget ", "-Bi"):
            self.assertNotIn(forbidden, text)

    def test_refuses_root_execution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env, log_file = self._make_fake_env(Path(tmp))
            env["HELYSIUM_TEST_EUID"] = "0"
            r = self._run_install(env)
            self.assertEqual(r.returncode, 1)
            self.assertIn("Do not run install.sh as root", r.stderr)
            self.assertEqual(log_file.read_text(encoding="utf-8"), "")

    def test_yay_installs_missing_deps_and_runs_makepkg_si(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script, pkg_dir = self._stage_isolated_repo(tmp_path)
            env, log_file = self._make_fake_env(tmp_path, include_bins=("pacman", "sudo", "git", "makepkg", "yay"))
            r = self._run_install(env, script_path=script)
            self.assertEqual(r.returncode, 0, r.stderr)
            calls = log_file.read_text(encoding="utf-8")
            self.assertIn("makepkg --printsrcinfo", calls)
            self.assertIn("yay -S --needed --asdeps python-materialyoucolor python-build", calls)
            self.assertNotIn("yay -Bi", calls)
            self.assertIn("makepkg -Cfsi", calls)
            self.assertFalse((pkg_dir / ".SRCINFO").exists())
            self.assertEqual(list(tmp_path.glob("helysium-srcinfo.*")), [])

    def test_paru_installs_missing_deps_and_runs_makepkg_si(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script, _ = self._stage_isolated_repo(tmp_path)
            env, log_file = self._make_fake_env(tmp_path, include_bins=("pacman", "sudo", "git", "makepkg", "paru"))
            r = self._run_install(env, script_path=script)
            self.assertEqual(r.returncode, 0, r.stderr)
            calls = log_file.read_text(encoding="utf-8")
            self.assertIn("paru -S --needed --asdeps python-materialyoucolor python-build", calls)
            self.assertIn("makepkg -Cfsi", calls)

    def test_official_deps_only_and_version_constraints_plus_arch_checkdepends(self) -> None:
        custom_srcinfo = (
            "pkgbase = helysium-cli\n"
            "\tdepends = python>=3.13\n"
            "\tdepends = python-pillow<=12.0-1\n"
            f"\tdepends_{HOST_ARCH} = arch-only-dep>=1.0\n"
            "\tdepends_otherarch = ignored-arch-dep\n"
            "\tmakedepends = python-hatchling\n"
            "\tcheckdepends = python-pytest\n"
            "\toptdepends = grim: optional\n"
            "pkgname = helysium-cli\n"
        )
        expected_missing = ("python>=3.13", "python-pillow<=12.0-1", "arch-only-dep>=1.0", "python-hatchling", "python-pytest")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script, _ = self._stage_isolated_repo(tmp_path)
            env, log_file = self._make_fake_env(
                tmp_path,
                include_bins=("pacman", "sudo", "git", "makepkg", "yay"),
                printsrcinfo_out=custom_srcinfo,
                missing_deps=expected_missing,
            )
            r = self._run_install(env, script_path=script)
            self.assertEqual(r.returncode, 0, r.stderr)
            calls = log_file.read_text(encoding="utf-8")
            self.assertIn(
                "yay -S --needed --asdeps python>=3.13 python-pillow<=12.0-1 arch-only-dep>=1.0 python-hatchling python-pytest",
                calls,
            )
            self.assertNotIn("ignored-arch-dep", calls)
            self.assertNotIn("grim", calls)

    def test_all_deps_already_satisfied_skips_helper_install(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script, _ = self._stage_isolated_repo(tmp_path)
            env, log_file = self._make_fake_env(
                tmp_path,
                include_bins=("pacman", "sudo", "git", "makepkg", "yay"),
                missing_deps=(),
            )
            r = self._run_install(env, script_path=script)
            self.assertEqual(r.returncode, 0, r.stderr)
            calls = log_file.read_text(encoding="utf-8")
            self.assertNotIn("yay -S", calls)
            self.assertIn("makepkg -Cfsi", calls)

    def test_both_helpers_installed_user_chooses_paru(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script, _ = self._stage_isolated_repo(tmp_path)
            env, log_file = self._make_fake_env(
                tmp_path, include_bins=("pacman", "sudo", "git", "makepkg", "yay", "paru")
            )
            r = self._run_install(env, stdin_text="2\n", script_path=script)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Selected AUR helper: paru", r.stdout)
            self.assertIn("paru -S --needed --asdeps", log_file.read_text(encoding="utf-8"))

    def test_no_helper_choose_yay_and_paru_bootstrap(self) -> None:
        for choice, helper in (("1\ny\n", "yay"), ("2\ny\n", "paru")):
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                script, _ = self._stage_isolated_repo(tmp_path)
                env, log_file = self._make_fake_env(tmp_path)
                r = self._run_install(env, stdin_text=choice, script_path=script)
                self.assertEqual(r.returncode, 0, r.stderr)
                calls = log_file.read_text(encoding="utf-8")
                self.assertIn(f"git clone --depth=1 https://aur.archlinux.org/{helper}.git", calls)
                self.assertIn(f"{helper} -S --needed --asdeps", calls)
                self.assertIn("makepkg -Cfsi", calls)

    def test_user_cancels_helper_choice_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script, _ = self._stage_isolated_repo(tmp_path)
            env, log_file = self._make_fake_env(tmp_path)
            r = self._run_install(env, stdin_text="q\n", script_path=script)
            self.assertEqual(r.returncode, 0)
            self.assertIn("Installation cancelled", r.stdout)
            self.assertNotIn("git clone", log_file.read_text(encoding="utf-8"))

    def test_missing_prerequisites_declined_exits_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script, _ = self._stage_isolated_repo(tmp_path)
            env, log_file = self._make_fake_env(
                tmp_path, include_bins=("pacman", "sudo", "makepkg"), base_devel_installed=False
            )
            r = self._run_install(env, stdin_text="n\n", script_path=script)
            self.assertEqual(r.returncode, 1)
            self.assertIn("Missing official prerequisites: git base-devel", r.stderr)
            self.assertNotIn("sudo pacman", log_file.read_text(encoding="utf-8"))

    def test_helper_bootstrap_failure_exits_nonzero_and_cleans_tmp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script, _ = self._stage_isolated_repo(tmp_path)
            env, _ = self._make_fake_env(tmp_path, makepkg_helper_rc=1)
            r = self._run_install(env, stdin_text="1\ny\n", script_path=script)
            self.assertEqual(r.returncode, 1)
            self.assertIn("Failed to build or install AUR helper 'yay'", r.stderr)
            self.assertEqual(list(tmp_path.glob("helysium-aur-helper.*")), [])

    def test_printsrcinfo_failure_aborts_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script, _ = self._stage_isolated_repo(tmp_path)
            env, log_file = self._make_fake_env(
                tmp_path, include_bins=("pacman", "sudo", "git", "makepkg", "yay"), printsrcinfo_rc=1
            )
            r = self._run_install(env, script_path=script)
            self.assertEqual(r.returncode, 1)
            self.assertIn("Failed to generate .SRCINFO", r.stderr)
            self.assertNotIn("yay -S", log_file.read_text(encoding="utf-8"))
            self.assertEqual(list(tmp_path.glob("helysium-srcinfo.*")), [])

    def test_dependency_resolution_failure_stops_before_makepkg(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script, _ = self._stage_isolated_repo(tmp_path)
            env, log_file = self._make_fake_env(
                tmp_path,
                include_bins=("pacman", "sudo", "git", "makepkg", "yay"),
                yay_rc=1,
                yay_stderr="could not satisfy dependencies: python-materialyoucolor",
            )
            r = self._run_install(env, script_path=script)
            self.assertEqual(r.returncode, 1)
            self.assertIn("Failed to resolve or install dependencies", r.stderr)
            self.assertIn("python-materialyoucolor", r.stderr)
            self.assertNotIn("built and installed successfully", r.stdout)
            self.assertNotIn("makepkg -Cfsi", log_file.read_text(encoding="utf-8"))
            self.assertEqual(list(tmp_path.glob("helysium-srcinfo.*")), [])

    def test_makepkg_build_failure_reports_error_and_never_claims_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script, _ = self._stage_isolated_repo(tmp_path)
            env, _ = self._make_fake_env(
                tmp_path,
                include_bins=("pacman", "sudo", "git", "makepkg", "yay"),
                makepkg_pkg_rc=1,
            )
            r = self._run_install(env, script_path=script)
            self.assertEqual(r.returncode, 1)
            self.assertIn("Failed to build or install HelysIum-cli with 'makepkg -Cfsi'", r.stderr)
            self.assertNotIn("built and installed successfully", r.stdout)
            self.assertEqual(list(tmp_path.glob("helysium-srcinfo.*")), [])

    def test_interactive_cleanbuild_all_choice_never_exposes_or_deletes_local_srcinfo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script, pkg_dir = self._stage_isolated_repo(tmp_path)
            preexisting = pkg_dir / ".SRCINFO"
            preexisting.write_text("# user preexisting srcinfo\n", encoding="utf-8")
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
            r = self._run_install(env, stdin_text="A\n", script_path=script)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(answer_file.read_text(encoding="utf-8").strip(), "A")
            # Preexisting .SRCINFO in packaging/arch is completely untouched
            self.assertEqual(preexisting.read_text(encoding="utf-8"), "# user preexisting srcinfo\n")

    def test_interruption_cleans_temp_srcinfo_and_preserves_repo_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script, pkg_dir = self._stage_isolated_repo(tmp_path)
            preexisting = pkg_dir / ".SRCINFO"
            preexisting.write_text("# preexisting\n", encoding="utf-8")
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
            os.killpg(proc.pid, signal.SIGINT)
            proc.communicate(timeout=5)
            self.assertEqual(list(tmp_path.glob("helysium-srcinfo.*")), [])
            self.assertEqual(preexisting.read_text(encoding="utf-8"), "# preexisting\n")


if __name__ == "__main__":
    unittest.main()
