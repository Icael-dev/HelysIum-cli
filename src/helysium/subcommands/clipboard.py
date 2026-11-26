import subprocess
from argparse import Namespace

from helysium.utils.deps import fail_command, require_binary


class Command:
    args: Namespace

    def __init__(self, args: Namespace) -> None:
        self.args = args

    def run(self) -> None:
        require_binary("cliphist", purpose="access clipboard history")
        require_binary("fuzzel", purpose="select a clipboard entry")
        if not self.args.delete:
            require_binary("wl-copy", purpose="copy the selected entry to the clipboard")

        clip_proc = subprocess.run(["cliphist", "list"], capture_output=True, check=False)
        if clip_proc.returncode != 0:
            detail = clip_proc.stderr.decode(errors="replace").strip()
            fail_command(f"cliphist list failed (exit code {clip_proc.returncode}){f': {detail}' if detail else ''}")

        if self.args.delete:
            args = ["--prompt=del > ", "--placeholder=Delete from clipboard"]
        else:
            args = ["--placeholder=Type to search clipboard"]

        picker_proc = subprocess.run(
            ["fuzzel", "--dmenu", *args],
            input=clip_proc.stdout,
            capture_output=True,
            check=False,
        )
        if picker_proc.returncode == 1:
            return
        if picker_proc.returncode != 0:
            detail = picker_proc.stderr.decode(errors="replace").strip()
            fail_command(f"fuzzel failed (exit code {picker_proc.returncode}){f': {detail}' if detail else ''}")
        if not picker_proc.stdout.strip():
            return

        chosen = picker_proc.stdout
        if self.args.delete:
            del_proc = subprocess.run(["cliphist", "delete"], input=chosen, capture_output=True, check=False)
            if del_proc.returncode != 0:
                detail = del_proc.stderr.decode(errors="replace").strip()
                fail_command(f"cliphist delete failed (exit code {del_proc.returncode}){f': {detail}' if detail else ''}")
        else:
            dec_proc = subprocess.run(["cliphist", "decode"], input=chosen, capture_output=True, check=False)
            if dec_proc.returncode != 0:
                detail = dec_proc.stderr.decode(errors="replace").strip()
                fail_command(f"cliphist decode failed (exit code {dec_proc.returncode}){f': {detail}' if detail else ''}")
            copy_proc = subprocess.run(["wl-copy"], input=dec_proc.stdout, capture_output=True, check=False)
            if copy_proc.returncode != 0:
                detail = copy_proc.stderr.decode(errors="replace").strip()
                fail_command(f"wl-copy failed (exit code {copy_proc.returncode}){f': {detail}' if detail else ''}")
