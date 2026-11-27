import importlib.metadata
import shutil
import subprocess
import sys
from pathlib import Path

from helysium._version import __version__ as _SOURCE_VERSION
from helysium.utils.dots.packages import ArchInstaller
from helysium.utils.dots.source import DotsSource, SourceError
from helysium.utils.dots.state import DotsState
from helysium.utils.paths import config_dir

PKGS = ("helysium-shell", "helysium-cli", "quickshell")
INDENT = "    "


def _header(text: str, suffix: str = "") -> None:
    suffix = f" {suffix}" if suffix else ""
    if sys.stdout.isatty():
        print(f"\033[1;36m{text}\033[0m{suffix}")
    else:
        print(f"{text}{suffix}")


def _rows(pairs: list[tuple[str, str]], align: bool = False) -> None:
    dim = sys.stdout.isatty()
    width = max((len(key) for key, _ in pairs), default=0) if align else 0
    for key, value in pairs:
        if dim:
            value = f"\033[2m{value}\033[0m"
        label = key.ljust(width) if align else f"{key}:"
        print(f"{INDENT}{label}  {value}" if align else f"{INDENT}{label} {value}")


def _commit(commit: str, message: str) -> str:
    sha = commit[:7]
    subject = message.splitlines()[0] if message else ""
    return f"{sha} ({subject})" if subject else sha


def _commit_from_meta(meta: tuple[str, str] | None) -> str:
    if meta:
        commit, message = meta
        return _commit(commit, message)
    return "unknown"


def fetch_git_metadata(repo_dir: Path, branch: str = "upstream/main") -> tuple[str, str] | None:
    try:
        output = subprocess.check_output(
            ["git", "-C", repo_dir, "show", "-s", "--format=%H%x00%s", branch],
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None

    commit, separator, message = output.rstrip("\n").partition("\0")
    return (commit, message) if separator else None


def print_packages() -> None:
    if not shutil.which("pacman"):
        _header("Packages:", "not on Arch")
        return

    _header("Packages:")
    installer = ArchInstaller("")  # Dummy helper cause we only use query
    installed = [(pkg, installer.query(pkg)) for pkg in PKGS]
    missing = [(pkg, "not installed") for pkg, result in installed if result is None]
    present = [result for _, result in installed if result is not None]
    _rows(missing + present, align=True)


def print_dots_version() -> None:
    state = DotsState.load()
    if state.applied_rev is None:
        _header("Dots:", "not installed")
        return

    _header("Dots:")
    source = DotsSource()
    try:
        message = source.commit_message_at(state.applied_rev)
    except (SourceError, FileNotFoundError):
        message = ""
    components = ", ".join(state.enabled_components) or "none"
    _rows(
        [
            ("Commit", _commit(state.applied_rev, message)),
            ("Components", components),
            ("AUR helper", state.aur_helper if shutil.which("pacman") else "not on Arch"),
        ]
    )


def _is_valid_version_output(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    return all(ch.isprintable() or ch in "\n\r\t" for ch in stripped)


def _print_shell_version() -> None:
    helper = Path("/usr/lib/helysium/version")
    try:
        proc = subprocess.run([str(helper), "-s"], capture_output=True, text=True, check=False)
    except FileNotFoundError:
        _header("Shell:", "version helper not available")
        return
    except PermissionError:
        _header("Shell:", "version helper not executable")
        return
    except OSError as exc:
        _header("Shell:", f"version helper unavailable ({exc.strerror or exc})")
        return

    if proc.returncode != 0:
        _header("Shell:", f"version helper failed (exit code {proc.returncode})")
        return

    shell_ver = proc.stdout.strip()
    if not _is_valid_version_output(shell_ver):
        _header("Shell:", "version unknown (invalid or empty output)")
        return

    _header("Shell:")
    print(f"{INDENT}{shell_ver}")


def _print_quickshell_version() -> None:
    if not shutil.which("qs"):
        _header("Quickshell:", "not in PATH")
        return

    try:
        proc = subprocess.run(["qs", "--version"], capture_output=True, text=True, check=False)
    except FileNotFoundError:
        _header("Quickshell:", "not in PATH")
        return
    except PermissionError:
        _header("Quickshell:", "not executable")
        return
    except OSError as exc:
        _header("Quickshell:", f"unavailable ({exc.strerror or exc})")
        return

    if proc.returncode != 0:
        _header("Quickshell:", f"failed to query version (exit code {proc.returncode})")
        return

    qs_ver = proc.stdout.strip()
    if not _is_valid_version_output(qs_ver):
        _header("Quickshell:", "version unknown (invalid or empty output)")
        return

    _header("Quickshell:")
    print(f"{INDENT}{qs_ver}")


def get_cli_version() -> str:
    """Return the installed helysium package version, falling back to source _version.py."""
    try:
        return importlib.metadata.version("helysium")
    except importlib.metadata.PackageNotFoundError:
        return _SOURCE_VERSION


def print_version() -> None:
    _header("HelysIum-cli:", get_cli_version())

    print()
    print_packages()

    print()
    print_dots_version()

    print()
    _print_shell_version()

    print()
    _print_quickshell_version()

    local_shell_dir = config_dir / "quickshell/helysium"
    if local_shell_dir.exists():
        print()
        _header("Local copy of shell found:")
        upstream_metadata = fetch_git_metadata(local_shell_dir)
        local_metadata = fetch_git_metadata(local_shell_dir, "HEAD")
        _rows(
            [
                ("Last merged upstream commit", _commit_from_meta(upstream_metadata)),
                ("Last local commit", _commit_from_meta(local_metadata)),
            ]
        )
