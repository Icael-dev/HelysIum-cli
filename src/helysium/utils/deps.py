import shutil
import sys
from typing import Never

from helysium.utils.io import WARNING_COLOUR, fatal, format_msg

PACKAGE_HINTS: dict[str, str] = {
    "cliphist": "cliphist",
    "dconf": "dconf",
    "ffmpeg": "ffmpeg",
    "ffprobe": "ffmpeg",
    "fuzzel": "fuzzel",
    "gdbus": "glib2",
    "gpu-screen-recorder": "gpu-screen-recorder",
    "grim": "grim",
    "killall": "psmisc",
    "loginctl": "systemd",
    "notify-send": "libnotify",
    "pidof": "procps-ng",
    "pkill": "procps-ng",
    "qs": "quickshell-git",
    "sass": "dart-sass",
    "slurp": "slurp",
    "swappy": "swappy",
    "systemctl": "systemd",
    "wl-copy": "wl-clipboard",
}


AUR_PACKAGES: frozenset[str] = frozenset(
    {
        "papirus-folders",
        "python-materialyoucolor",
        "quickshell-git",
    }
)


def detect_aur_helper() -> str | None:
    """Detect an installed AUR helper without installing anything or requiring root.

    Checks `yay` first, then `paru`. Returns None if neither is available.
    """
    for helper in ("yay", "paru"):
        if shutil.which(helper) is not None:
            return helper
    return None


def package_source(package: str) -> str:
    """Return 'AUR' for AUR packages, otherwise 'official Arch repos'."""
    return "AUR" if package in AUR_PACKAGES else "official Arch repos"


def package_install_hint(package: str, *, aur_helper: str | None = None) -> str:
    """Return a clear, actionable install suggestion distinguishing official repos vs AUR."""
    if package not in AUR_PACKAGES:
        return f"official Arch package '{package}' (install with 'sudo pacman -S {package}')"

    helper = aur_helper if aur_helper is not None else detect_aur_helper()
    if helper:
        return f"AUR package '{package}' (detected AUR helper '{helper}': run '{helper} -S {package}')"
    return (
        f"AUR package '{package}' (no AUR helper detected; install manually via "
        f"'git clone https://aur.archlinux.org/{package}.git && cd {package} && makepkg -si', "
        "or install yay/paru first)"
    )


def warn_stderr(msg: str, prefix: bool = True) -> None:
    """Print a formatted warning message to stderr without polluting stdout."""
    print(format_msg(WARNING_COLOUR, prefix, f"Warning: {msg}"), file=sys.stderr)


def missing_binary_message(
    binary: str,
    *,
    purpose: str | None = None,
    package: str | None = None,
    required: bool = True,
) -> str:
    pkg = package if package is not None else PACKAGE_HINTS.get(binary)
    kind = "required executable" if required else "optional executable"
    details: list[str] = []
    if purpose:
        details.append(f"needed to {purpose}" if required else f"skipping {purpose}")
    if pkg:
        details.append(f"install Arch package '{pkg}'")
    suffix = f" ({'; '.join(details)})" if details else ""
    return f"{kind} '{binary}' not found in PATH{suffix}"


def require_binary(binary: str, *, purpose: str | None = None, package: str | None = None) -> str:
    """Return path to a required executable or exit cleanly with a diagnostic on stderr."""
    path = shutil.which(binary)
    if path is None:
        fatal(missing_binary_message(binary, purpose=purpose, package=package, required=True))
    return path


def check_optional_binary(binary: str, *, purpose: str | None = None, package: str | None = None) -> str | None:
    """Return path to an optional executable, or emit a diagnostic on stderr and return None."""
    path = shutil.which(binary)
    if path is None:
        warn_stderr(missing_binary_message(binary, purpose=purpose, package=package, required=False))
        return None
    return path


def fail_command(msg: str) -> Never:
    """Exit cleanly with an error diagnostic on stderr."""
    fatal(msg)
