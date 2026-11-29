import os
import re
import subprocess
import sys
from argparse import Namespace

from helysium.utils.deps import require_binary
from helysium.utils.io import confirm, fatal, info

_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_LOCKABLE_SESSION_TYPES = frozenset({"wayland", "x11"})

_POLKIT_MARKERS = (
    "access denied",
    "authentication",
    "interactive authentication required",
    "not authorized",
    "permission denied",
    "polkit",
)

_SYSTEMD_ENV_MARKERS = (
    "failed to connect to bus",
    "failed to connect to system scope bus",
    "not been booted with systemd",
    "systemd",
)


def _is_valid_session_id(value: str) -> bool:
    return bool(value) and value not in ("auto", "all") and _SESSION_ID_RE.match(value) is not None


def _classify_loginctl_error(action: str, returncode: int, detail: str) -> str:
    lower = detail.lower()
    suffix = f": {detail}" if detail else ""

    if any(marker in lower for marker in _POLKIT_MARKERS):
        return f"session '{action}' refused by Polkit/systemd (exit code {returncode}){suffix}"

    if any(marker in lower for marker in _SYSTEMD_ENV_MARKERS):
        return f"incompatible system environment (systemd-logind unavailable, exit code {returncode}){suffix}"

    return f"loginctl {action} failed (exit code {returncode}){suffix}"


def _resolve_current_session_id(loginctl_path: str) -> str | None:
    """Resolve the exact systemd-logind session ID for the calling process.

    Checks XDG_SESSION_ID first, then falls back to `loginctl show-session auto`
    which resolves only the calling process's own logind session (never all
    sessions of the user or machine).
    """
    env_sid = os.environ.get("XDG_SESSION_ID", "").strip()
    if _is_valid_session_id(env_sid):
        return env_sid

    try:
        proc = subprocess.run(
            [loginctl_path, "show-session", "auto", "--property=Id", "--value"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        fatal(f"failed to query current session via loginctl: {exc}")

    if proc.returncode != 0:
        return None

    sid = proc.stdout.strip()
    return sid if _is_valid_session_id(sid) else None


def _query_session_properties(loginctl_path: str, session_id: str) -> dict[str, str]:
    try:
        proc = subprocess.run(
            [loginctl_path, "show-session", session_id, "--property=Type", "--property=Remote"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        fatal(f"failed to inspect session '{session_id}' via loginctl: {exc}")

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        fatal(_classify_loginctl_error(f"show-session {session_id}", proc.returncode, detail))

    props: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        key, sep, val = line.partition("=")
        if sep:
            props[key.strip()] = val.strip()
    return props


class Command:
    args: Namespace

    def __init__(self, args: Namespace) -> None:
        self.args = args

    def run(self) -> None:
        action = getattr(self.args, "session_action", None)
        if action not in ("lock", "logout"):
            fatal(f"unknown or missing session action: {action!r} (expected one of: lock, logout)")

        if sys.platform != "linux":
            fatal("session commands are only supported on Linux with systemd-logind")

        if action == "lock":
            self._run_lock()
        else:
            self._run_logout()

    def _run_lock(self) -> None:
        loginctl_path = require_binary("loginctl", purpose="lock the current session", package="systemd")
        session_id = _resolve_current_session_id(loginctl_path)
        if session_id is None:
            fatal("no lockable current session found (unable to identify an active systemd-logind session)")

        props = _query_session_properties(loginctl_path, session_id)
        session_type = props.get("Type", "").lower()
        is_remote = props.get("Remote", "").lower() == "yes"
        if is_remote or session_type not in _LOCKABLE_SESSION_TYPES:
            reason = "remote/SSH session" if is_remote else f"non-graphical session type '{session_type or 'unknown'}'"
            fatal(f"current session '{session_id}' is not lockable ({reason})")

        try:
            proc = subprocess.run(
                [loginctl_path, "lock-session", session_id],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as exc:
            fatal(f"failed to launch loginctl lock-session: {exc}")

        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            fatal(_classify_loginctl_error("lock-session", proc.returncode, detail))

        info(f"Session '{session_id}' lock requested.")

    def _run_logout(self) -> None:
        loginctl_path = require_binary("loginctl", purpose="log out of the current session", package="systemd")
        session_id = _resolve_current_session_id(loginctl_path)
        if session_id is None:
            fatal("unable to identify the current session; refusing to terminate any session")

        if not getattr(self.args, "yes", False):
            if not confirm(f"Are you sure you want to log out of session '{session_id}'?", default=False):
                info("Cancelled: logout.")
                return

        try:
            proc = subprocess.run(
                [loginctl_path, "terminate-session", session_id],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as exc:
            fatal(f"failed to launch loginctl terminate-session: {exc}")

        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            fatal(_classify_loginctl_error("terminate-session", proc.returncode, detail))

        info(f"Session '{session_id}' terminated.")
