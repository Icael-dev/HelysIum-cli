import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALL_SH = REPO_ROOT / "install.sh"


def _write_exec(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


class TestInstallSh(unittest.TestCase):
    def _make_fake_env(
        self,
        tmp: Path,
        *,
        include_bins: tuple[str, ...] = ("pacman", "sudo", "git", "makepkg"),
        base_devel_installed: bool = True,
        yay_rc: int = 0,
        yay_stderr: str = "",
        paru_rc: int = 0,
        git_clone_rc: int = 0,
        makepkg_rc: int = 0,
        os_release_content: str = 'ID=arch\nPRETTY_NAME="Arch Linux"\n',
    ) -> tuple[dict[str, str], Path]:
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        log_file = tmp / "calls.log"
        log_file.write_text("", encoding="utf-8")

        os_release = tmp / "os-release"
        os_release.write_text(os_release_content, encoding="utf-8")

        # Always provide minimal coreutils symlinks/wrappers needed by install.sh
        for util in ("bash", "grep", "head", "cut", "tr", "rm", "mktemp", "dirname", "basename", "mkdir", "cat", "chmod", "id"):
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

    def _run_install(self, env: dict[str, str], stdin_text: str = "") -> subprocess.CompletedProcess:
        return subprocess.run(
            ["/usr/bin/env", "bash", str(INSTALL_SH)],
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
            env, _ = self._make_fake_env(
                Path(tmp),
                include_bins=("pacman", "sudo", "git", "makepkg", "yay"),
                yay_rc=1,
                yay_stderr="could not satisfy dependencies: python-materialyoucolor",
            )
            r = self._run_install(env)
            self.assertEqual(r.returncode, 1)
            self.assertIn("Failed to build or install HelysIum-cli", r.stderr)
            self.assertIn("python-materialyoucolor", r.stderr)
            self.assertNotIn("built and installed successfully", r.stdout)


if __name__ == "__main__":
    unittest.main()
