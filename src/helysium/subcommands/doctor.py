import importlib.util
import json
import os
import platform
import shutil
import sys
from argparse import Namespace
from dataclasses import dataclass
from pathlib import Path

from helysium.subcommands.emoji import get_user_emojis_path
from helysium.utils import hypr
from helysium.utils.deps import detect_aur_helper, package_install_hint, package_source
from helysium.utils.dots.manifest import Manifest, ManifestError
from helysium.utils.io import info
from helysium.utils.paths import (
    c_config_dir,
    cli_data_dir,
    dots_dir,
    dots_state_path,
    user_config_path,
)

STATUS_OK = "OK"
STATUS_WARNING = "WARNING"
STATUS_ERROR = "ERROR"
STATUS_SKIPPED = "SKIPPED"


@dataclass(frozen=True)
class CheckResult:
    category: str
    name: str
    status: str
    detail: str
    suggestion: str | None = None


def _read_os_release(path: Path = Path("/etc/os-release")) -> dict[str, str] | None:
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return None
    data: dict[str, str] = {}
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        data[key.strip()] = val.strip().strip('"').strip("'")
    return data


class Command:
    args: Namespace

    def __init__(self, args: Namespace) -> None:
        self.args = args

    def run(self) -> None:
        results = self.collect_checks()
        self.print_report(results)
        if any(r.status == STATUS_ERROR for r in results):
            raise SystemExit(1)

    def collect_checks(self) -> list[CheckResult]:
        results: list[CheckResult] = []
        results.extend(self._check_environment())
        results.extend(self._check_required_dependencies())
        results.extend(self._check_optional_dependencies())
        results.extend(self._check_config_and_state())
        return results

    def _check_environment(self) -> list[CheckResult]:
        checks: list[CheckResult] = []

        os_info = _read_os_release()
        if os_info and (os_info.get("PRETTY_NAME") or os_info.get("NAME")):
            distro = os_info.get("PRETTY_NAME") or os_info.get("NAME", "unknown")
            checks.append(CheckResult("Environment", "Linux distribution", STATUS_OK, distro))
        else:
            checks.append(
                CheckResult(
                    "Environment",
                    "Linux distribution",
                    STATUS_WARNING,
                    "unable to read /etc/os-release",
                    "Verify /etc/os-release exists and is readable.",
                )
            )

        checks.append(
            CheckResult(
                "Environment",
                "Architecture",
                STATUS_OK,
                f"{platform.machine()} ({platform.system()} {platform.release()})",
            )
        )

        session_type = os.getenv("XDG_SESSION_TYPE")
        desktop = os.getenv("XDG_CURRENT_DESKTOP")
        if session_type or desktop:
            checks.append(
                CheckResult(
                    "Environment",
                    "Session",
                    STATUS_OK,
                    f"type={session_type or 'unset'}, desktop={desktop or 'unset'}",
                )
            )
        else:
            checks.append(
                CheckResult(
                    "Environment",
                    "Session",
                    STATUS_WARNING,
                    "XDG_SESSION_TYPE and XDG_CURRENT_DESKTOP are not set",
                    "Start a Wayland/Hyprland graphical session for desktop commands.",
                )
            )

        # Report only presence (never raw sensitive values)
        runtime_set = bool(os.getenv("XDG_RUNTIME_DIR"))
        sig_set = bool(os.getenv("HYPRLAND_INSTANCE_SIGNATURE"))
        if not runtime_set or not sig_set:
            checks.append(
                CheckResult(
                    "Environment",
                    "Hyprland IPC",
                    STATUS_WARNING,
                    "Hyprland session variables are not set",
                    "Run inside an active Hyprland session to use Hyprland-dependent commands.",
                )
            )
        else:
            try:
                hypr.message("version")
                checks.append(CheckResult("Environment", "Hyprland IPC", STATUS_OK, "IPC socket reachable"))
            except hypr.HyprlandIPCError as exc:
                checks.append(
                    CheckResult(
                        "Environment",
                        "Hyprland IPC",
                        STATUS_WARNING,
                        str(exc),
                        "Verify Hyprland is running and its IPC socket is accessible.",
                    )
                )

        return checks

    def _check_required_dependencies(self) -> list[CheckResult]:
        checks: list[CheckResult] = []

        py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
        if sys.version_info >= (3, 13):
            checks.append(CheckResult("Required dependencies", "Python >= 3.13", STATUS_OK, py_ver))
        else:
            checks.append(
                CheckResult(
                    "Required dependencies",
                    "Python >= 3.13",
                    STATUS_ERROR,
                    f"found Python {py_ver}",
                    "Upgrade to Python 3.13 or newer.",
                )
            )

        aur_helper = detect_aur_helper()
        for mod_name, label, arch_pkg in (
            ("PIL", "Pillow (PIL)", "python-pillow"),
            ("materialyoucolor", "materialyoucolor", "python-materialyoucolor"),
        ):
            if importlib.util.find_spec(mod_name) is not None:
                checks.append(CheckResult("Required dependencies", label, STATUS_OK, "installed"))
            else:
                checks.append(
                    CheckResult(
                        "Required dependencies",
                        label,
                        STATUS_ERROR,
                        f"Python module '{mod_name}' not found (source: {package_source(arch_pkg)})",
                        f"Install {package_install_hint(arch_pkg, aur_helper=aur_helper)}.",
                    )
                )

        return checks

    def _check_optional_dependencies(self) -> list[CheckResult]:
        checks: list[CheckResult] = []

        optional_bins = [
            ("git", "git", "dotfiles install/update"),
            ("qs", "quickshell-git", "shell IPC and region picker"),
            ("grim", "grim", "screenshots"),
            ("slurp", "slurp", "region selection"),
            ("swappy", "swappy", "screenshot annotation"),
            ("gpu-screen-recorder", "gpu-screen-recorder", "screen recording"),
            ("pidof", "procps-ng", "screen recording status check"),
            ("pkill", "procps-ng", "screen recording stop/pause"),
            ("wl-copy", "wl-clipboard", "clipboard copy"),
            ("cliphist", "cliphist", "clipboard history"),
            ("fuzzel", "fuzzel", "clipboard and emoji pickers"),
            ("ffmpeg", "ffmpeg", "video wallpaper frame extraction"),
            ("ffprobe", "ffmpeg", "video wallpaper size detection"),
            ("notify-send", "libnotify", "desktop notifications"),
            ("gdbus", "glib2", "closing desktop notifications"),
            ("dconf", "dconf", "GTK/GNOME theme sync"),
            ("killall", "psmisc", "live btop/htop/cava theme reload"),
            ("sass", "dart-sass", "Discord theme compilation"),
            ("papirus-folders", "papirus-folders", "Papirus folder colour sync"),
        ]

        aur_helper = detect_aur_helper()
        for binary, pkg, feature in optional_bins:
            if shutil.which(binary):
                checks.append(CheckResult("Optional dependencies", binary, STATUS_OK, f"available ({feature})"))
            else:
                checks.append(
                    CheckResult(
                        "Optional dependencies",
                        binary,
                        STATUS_WARNING,
                        f"not found in PATH ({feature}; source: {package_source(pkg)})",
                        f"If you use {feature}, install {package_install_hint(pkg, aur_helper=aur_helper)}.",
                    )
                )

        if shutil.which("pacman"):
            if aur_helper:
                checks.append(
                    CheckResult("Optional dependencies", "AUR helper", STATUS_OK, f"detected '{aur_helper}'")
                )
            else:
                checks.append(
                    CheckResult(
                        "Optional dependencies",
                        "AUR helper",
                        STATUS_WARNING,
                        "no AUR helper (yay or paru) detected in PATH",
                        "Install 'yay' or 'paru' manually if you want helper-assisted AUR installs "
                        "(HelysIum does not auto-install an AUR helper).",
                    )
                )
        else:
            checks.append(
                CheckResult("Optional dependencies", "AUR helper", STATUS_SKIPPED, "pacman not found (non-Arch system)")
            )

        return checks

    def _check_config_and_state(self) -> list[CheckResult]:
        checks: list[CheckResult] = []

        # Config directory
        try:
            if c_config_dir.is_dir():
                if os.access(c_config_dir, os.R_OK | os.X_OK):
                    checks.append(CheckResult("Configuration & state", "Config directory", STATUS_OK, str(c_config_dir)))
                else:
                    checks.append(
                        CheckResult(
                            "Configuration & state",
                            "Config directory",
                            STATUS_ERROR,
                            f"permission denied reading {c_config_dir}",
                            f"Fix read/execute permissions on {c_config_dir}.",
                        )
                    )
            else:
                checks.append(
                    CheckResult(
                        "Configuration & state",
                        "Config directory",
                        STATUS_WARNING,
                        f"{c_config_dir} does not exist",
                        "Default settings are used until ~/.config/helysium is created.",
                    )
                )
        except OSError as exc:
            checks.append(
                CheckResult(
                    "Configuration & state",
                    "Config directory",
                    STATUS_ERROR,
                    f"unable to inspect {c_config_dir}: {exc}",
                    f"Check filesystem permissions for {c_config_dir}.",
                )
            )

        # cli.json
        checks.append(self._check_json_file("CLI config (cli.json)", user_config_path, required_msg="defaults will be used"))

        # dots-state.json
        checks.append(self._check_dots_state_file())

        # local manifest.toml (strictly read-only, no clone/fetch)
        checks.append(self._check_local_manifest())

        # emoji data
        user_emojis = get_user_emojis_path()
        packaged_emojis = cli_data_dir / "emojis.txt"
        if user_emojis.is_file() and os.access(user_emojis, os.R_OK):
            checks.append(CheckResult("Configuration & state", "Emoji data", STATUS_OK, f"user file ({user_emojis})"))
        elif packaged_emojis.is_file() and os.access(packaged_emojis, os.R_OK):
            checks.append(CheckResult("Configuration & state", "Emoji data", STATUS_OK, f"packaged ({packaged_emojis})"))
        else:
            checks.append(
                CheckResult(
                    "Configuration & state",
                    "Emoji data",
                    STATUS_WARNING,
                    "no readable emojis.txt found",
                    "Run 'helysium emoji --fetch' to download emoji data into XDG_DATA_HOME.",
                )
            )

        return checks

    def _check_json_file(self, label: str, path: Path, *, required_msg: str) -> CheckResult:
        try:
            if not path.exists():
                return CheckResult("Configuration & state", label, STATUS_SKIPPED, f"not present ({required_msg})")
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return CheckResult(
                    "Configuration & state",
                    label,
                    STATUS_ERROR,
                    f"{path} must contain a JSON object",
                    f"Fix the JSON structure in {path}.",
                )
            return CheckResult("Configuration & state", label, STATUS_OK, f"valid JSON ({path})")
        except PermissionError:
            return CheckResult(
                "Configuration & state",
                label,
                STATUS_ERROR,
                f"permission denied reading {path}",
                f"Restore read permissions on {path}.",
            )
        except json.JSONDecodeError as exc:
            return CheckResult(
                "Configuration & state",
                label,
                STATUS_ERROR,
                f"invalid JSON in {path}: {exc}",
                f"Correct the syntax error in {path}.",
            )
        except OSError as exc:
            return CheckResult(
                "Configuration & state",
                label,
                STATUS_ERROR,
                f"failed to read {path}: {exc}",
                f"Verify {path} is accessible.",
            )

    def _check_dots_state_file(self) -> CheckResult:
        res = self._check_json_file("Dots state (dots-state.json)", dots_state_path, required_msg="dotfiles not installed via CLI")
        if res.status != STATUS_OK:
            return res
        try:
            data = json.loads(dots_state_path.read_text(encoding="utf-8"))
        except OSError:
            return res
        if data.get("applied_rev") is None:
            return CheckResult(
                "Configuration & state",
                "Dots state (dots-state.json)",
                STATUS_WARNING,
                "incomplete installation state (applied_rev is null)",
                "Re-run 'helysium install' to complete dotfiles deployment.",
            )
        comps = data.get("enabled_components", [])
        pkgs = data.get("packages", {})
        return CheckResult(
            "Configuration & state",
            "Dots state (dots-state.json)",
            STATUS_OK,
            f"rev={str(data['applied_rev'])[:7]}, {len(comps)} component(s), {len(pkgs)} tracked package(s)",
        )

    def _check_local_manifest(self) -> CheckResult:
        manifest_path = dots_dir / "manifest.toml"
        try:
            if not dots_dir.exists():
                return CheckResult(
                    "Configuration & state",
                    "Local dotfiles manifest",
                    STATUS_SKIPPED,
                    f"dotfiles repo not cloned at {dots_dir}",
                    "Run 'helysium install' when you are ready to clone and deploy dotfiles.",
                )
            if not manifest_path.is_file():
                return CheckResult(
                    "Configuration & state",
                    "Local dotfiles manifest",
                    STATUS_WARNING,
                    f"manifest.toml not found in {dots_dir}",
                    "Verify the local dotfiles clone is complete.",
                )
            manifest = Manifest.parse(manifest_path.read_text(encoding="utf-8"))
            return CheckResult(
                "Configuration & state",
                "Local dotfiles manifest",
                STATUS_OK,
                f"readable ({len(manifest.components)} component(s))",
            )
        except PermissionError:
            return CheckResult(
                "Configuration & state",
                "Local dotfiles manifest",
                STATUS_ERROR,
                f"permission denied reading {manifest_path}",
                f"Fix read permissions on {manifest_path}.",
            )
        except (ManifestError, OSError) as exc:
            return CheckResult(
                "Configuration & state",
                "Local dotfiles manifest",
                STATUS_ERROR,
                f"invalid or unreadable manifest ({exc})",
                f"Inspect {manifest_path} for syntax or filesystem errors.",
            )

    def print_report(self, results: list[CheckResult]) -> None:
        current_category: str | None = None
        for r in results:
            if r.category != current_category:
                if current_category is not None:
                    print()
                print(f"== {r.category} ==")
                current_category = r.category
            print(f"  [{r.status:<7}] {r.name}: {r.detail}")
            if r.suggestion and r.status in (STATUS_WARNING, STATUS_ERROR):
                print(f"            -> {r.suggestion}")

        counts = {
            STATUS_OK: sum(1 for r in results if r.status == STATUS_OK),
            STATUS_WARNING: sum(1 for r in results if r.status == STATUS_WARNING),
            STATUS_ERROR: sum(1 for r in results if r.status == STATUS_ERROR),
            STATUS_SKIPPED: sum(1 for r in results if r.status == STATUS_SKIPPED),
        }
        print()
        info(
            f"Doctor summary: {counts[STATUS_OK]} OK, "
            f"{counts[STATUS_WARNING]} WARNING, "
            f"{counts[STATUS_ERROR]} ERROR, "
            f"{counts[STATUS_SKIPPED]} SKIPPED."
        )
