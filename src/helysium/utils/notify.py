import subprocess

from helysium.utils.deps import check_optional_binary, warn_stderr


def notify(*args: str) -> str:
    if not check_optional_binary("notify-send", purpose="desktop notification"):
        return ""
    proc = subprocess.run(
        ["notify-send", "-a", "helysium-cli", *args],
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        suffix = f": {detail}" if detail else ""
        warn_stderr(f"notify-send failed with exit code {proc.returncode}{suffix}")
        return ""
    return proc.stdout.strip()


def close_notification(id: str) -> None:
    notif_id = id.strip()
    if not notif_id:
        return
    if not check_optional_binary("gdbus", purpose="closing desktop notification"):
        return
    subprocess.run(
        [
            "gdbus",
            "call",
            "--session",
            "--dest=org.freedesktop.Notifications",
            "--object-path=/org/freedesktop/Notifications",
            "--method=org.freedesktop.Notifications.CloseNotification",
            notif_id,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
