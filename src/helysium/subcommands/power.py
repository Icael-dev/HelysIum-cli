import subprocess
import sys
from argparse import Namespace

from helysium.utils.deps import require_binary
from helysium.utils.io import confirm, fatal, info

# Maps CLI action -> (systemctl_verb, requires_confirmation, human_label)
POWER_ACTIONS: dict[str, tuple[str, bool, str]] = {
    "suspend": ("suspend", False, "suspend the system"),
    "hibernate": ("hibernate", True, "hibernate the system"),
    "suspend-then-hibernate": ("suspend-then-hibernate", True, "suspend then hibernate the system"),
    "shutdown": ("poweroff", True, "shut down the system"),
    "reboot": ("reboot", True, "reboot the system"),
}

_POLKIT_MARKERS = (
    "access denied",
    "authentication",
    "interactive authentication required",
    "not authorized",
    "permission denied",
    "polkit",
)

_HIBERNATE_MARKERS = (
    "cannot hibernate",
    "hibernate",
    "no swap",
    "not enough swap",
    "not supported",
    "resume",
    "sleep verb",
)

_SYSTEMD_ENV_MARKERS = (
    "failed to connect to bus",
    "failed to connect to system scope bus",
    "not been booted with systemd",
    "systemd",
)


def _classify_systemctl_error(action: str, verb: str, returncode: int, detail: str) -> str:
    lower = detail.lower()
    suffix = f": {detail}" if detail else ""

    if any(marker in lower for marker in _POLKIT_MARKERS):
        return f"power '{action}' refused by Polkit/systemd (exit code {returncode}){suffix}"

    if action in ("hibernate", "suspend-then-hibernate") and any(marker in lower for marker in _HIBERNATE_MARKERS):
        return f"hibernation is unavailable or not configured on this system (exit code {returncode}){suffix}"

    if any(marker in lower for marker in _SYSTEMD_ENV_MARKERS):
        return f"incompatible system environment (systemd/logind unavailable, exit code {returncode}){suffix}"

    return f"systemctl {verb} failed (exit code {returncode}){suffix}"


class Command:
    args: Namespace

    def __init__(self, args: Namespace) -> None:
        self.args = args

    def run(self) -> None:
        action = getattr(self.args, "power_action", None)
        if action not in POWER_ACTIONS:
            fatal(f"unknown or missing power action: {action!r} (expected one of: {', '.join(POWER_ACTIONS)})")

        if sys.platform != "linux":
            fatal("system power commands are only supported on Linux with systemd")

        verb, requires_confirmation, label = POWER_ACTIONS[action]
        systemctl_path = require_binary("systemctl", purpose=label, package="systemd")

        if requires_confirmation and not getattr(self.args, "yes", False):
            if not confirm(f"Are you sure you want to {label}?", default=False):
                info(f"Cancelled: {action}.")
                return

        try:
            proc = subprocess.run(
                [systemctl_path, verb],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as exc:
            fatal(f"failed to launch systemctl {verb}: {exc}")

        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            fatal(_classify_systemctl_error(action, verb, proc.returncode, detail))

        info(f"Power action '{action}' completed.")
