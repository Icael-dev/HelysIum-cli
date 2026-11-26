import subprocess
from argparse import Namespace
from datetime import datetime

from helysium.utils import hypr
from helysium.utils.deps import check_optional_binary, fail_command, require_binary, warn_stderr
from helysium.utils.notify import notify
from helysium.utils.paths import screenshots_cache_dir, screenshots_dir


class Command:
    args: Namespace

    def __init__(self, args: Namespace) -> None:
        self.args = args

    def run(self) -> None:
        if self.args.region:
            self.region()
        else:
            self.fullscreen()

    def region(self) -> None:
        if self.args.region == "slurp":
            require_binary("qs", purpose="open the screenshot region picker")
            proc = subprocess.run(
                ["qs", "-c", "helysium", "ipc", "call", "picker", "openFreeze" if self.args.freeze else "open"],
                check=False,
            )
            if proc.returncode != 0:
                fail_command(f"qs screenshot picker command failed (exit code {proc.returncode})")
        else:
            require_binary("grim", purpose="capture screenshot region")
            require_binary("swappy", purpose="annotate screenshot")
            try:
                sc_data = subprocess.check_output(["grim", "-l", "0", "-g", self.args.region.strip(), "-"])
            except subprocess.CalledProcessError as exc:
                fail_command(f"grim failed to capture region (exit code {exc.returncode})")
            swappy = subprocess.Popen(["swappy", "-f", "-"], stdin=subprocess.PIPE, start_new_session=True)

            # Ensure stdin is not None for the type checker
            if swappy.stdin:
                swappy.stdin.write(sc_data)
                swappy.stdin.close()

    def fullscreen(self) -> None:
        require_binary("grim", purpose="capture fullscreen screenshot")
        require_binary("wl-copy", purpose="copy screenshot to clipboard")

        cmd = ["grim"]
        try:
            monitors = hypr.message("monitors")
        except hypr.HyprlandIPCError as exc:
            fail_command(str(exc))

        focused_monitor = hypr.get_focused_monitor(monitors)
        if focused_monitor is None:
            warn_stderr("no focused Hyprland monitor found; capturing all outputs")
        elif focused_monitor.get("name"):
            cmd += ["-o", focused_monitor["name"]]
        cmd += ["-"]
        try:
            sc_data = subprocess.check_output(cmd)
        except subprocess.CalledProcessError as exc:
            fail_command(f"grim failed to capture screenshot (exit code {exc.returncode})")

        copy_proc = subprocess.run(["wl-copy"], input=sc_data, check=False)
        if copy_proc.returncode != 0:
            warn_stderr(f"wl-copy failed with exit code {copy_proc.returncode}")

        dest = screenshots_cache_dir / datetime.now().strftime("%Y%m%d%H%M%S")
        screenshots_cache_dir.mkdir(exist_ok=True, parents=True)
        dest.write_bytes(sc_data)

        action = notify(
            "-i",
            "image-x-generic-symbolic",
            "-h",
            f"STRING:image-path:{dest}",
            "--action=open=Open",
            "--action=save=Save",
            "Screenshot taken",
            f"Screenshot stored in {dest} and copied to clipboard",
        )

        if action == "open":
            if check_optional_binary("swappy", purpose="open screenshot editor"):
                subprocess.Popen(["swappy", "-f", dest], start_new_session=True)
        elif action == "save":
            new_dest = (screenshots_dir / dest.name).with_suffix(".png")
            new_dest.parent.mkdir(exist_ok=True, parents=True)
            dest.rename(new_dest)
            notify("Screenshot saved", f"Saved to {new_dest}")
