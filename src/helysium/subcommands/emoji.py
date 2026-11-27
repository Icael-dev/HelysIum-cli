import json
import os
import subprocess
from argparse import Namespace
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from helysium.utils.deps import fail_command, require_binary
from helysium.utils.paths import atomic_write, c_data_dir, cli_data_dir


def get_user_emojis_path() -> Path:
    xdg_data_home = os.getenv("XDG_DATA_HOME")
    if xdg_data_home:
        return Path(xdg_data_home) / "helysium" / "emojis.txt"
    return c_data_dir / "emojis.txt"


class Command:
    args: Namespace

    def __init__(self, args: Namespace) -> None:
        self.args = args

    def read_emojis(self) -> str:
        user_path = get_user_emojis_path()
        if user_path.is_file():
            return user_path.read_text(encoding="utf-8")

        packaged_path = cli_data_dir / "emojis.txt"
        if packaged_path.is_file():
            return packaged_path.read_text(encoding="utf-8")

        fail_command("emoji data file not found; run 'helysium emoji --fetch' to download it")

    def run(self) -> None:
        if self.args.picker:
            require_binary("fuzzel", purpose="open the emoji picker")
            require_binary("wl-copy", purpose="copy the selected emoji to the clipboard")

            emojis = self.read_emojis()
            picker_proc = subprocess.run(
                ["fuzzel", "--dmenu", "--placeholder=Type to search emojis"],
                input=emojis,
                text=True,
                capture_output=True,
                check=False,
            )
            if picker_proc.returncode == 1:
                return
            if picker_proc.returncode != 0:
                detail = picker_proc.stderr.strip()
                fail_command(f"fuzzel failed (exit code {picker_proc.returncode}){f': {detail}' if detail else ''}")

            parts = picker_proc.stdout.strip().split()
            if not parts:
                return

            copy_proc = subprocess.run(["wl-copy"], input=parts[0], text=True, capture_output=True, check=False)
            if copy_proc.returncode != 0:
                detail = copy_proc.stderr.strip()
                fail_command(f"wl-copy failed (exit code {copy_proc.returncode}){f': {detail}' if detail else ''}")
        elif self.args.fetch:
            self.fetch_emojis()
        else:
            print(self.read_emojis(), end="")

    def fetch_emojis(self) -> None:
        data = [
            "¿? question upside down reversed spanish",
            "← left arrow",
            "↑ up arrow",
            "→ right arrow",
            "↓ down arrow",
            "←↑→↓ all directions up down left right arrows",
            "⇇ leftwards paired arrows",
            "⇉ rightwards paired arrows",
            "⇈ upwards paired arrows",
            "⇊ downwards paired arrows",
            "⬱ three leftwards arrows",
            "⇶ three rightwards arrows",
            "• dot circle separator",
            "「」 japanese quote square bracket",
            "¯\\_(ツ)_/¯ shrug idk i dont know",
            "(ง🔥ﾛ🔥)ง person with fire eyes eyes on fire",
            "↵ enter key return",
            "° degrees",
            "™ tm trademark",
            "® registered trademark",
            "© copyright",
            "— em dash",
            "󰖳 windows super key",
        ]

        # Fetch emojis
        try:
            with urlopen(
                "https://raw.githubusercontent.com/milesj/emojibase/refs/heads/master/packages/data/en/compact.raw.json",
                timeout=30,
            ) as f:
                emojis = json.load(f)
        except (URLError, OSError, json.JSONDecodeError) as exc:
            fail_command(f"failed to fetch emoji data: {exc}")

        for emoji in emojis:
            line = [emoji["unicode"]]

            if "emoticon" in emoji:
                if isinstance(emoji["emoticon"], str):
                    line.append(emoji["emoticon"])
                else:
                    line.extend(emoji["emoticon"])

            line.append(emoji["label"])

            if "tags" in emoji:
                line.extend(emoji["tags"])

            data.append(" ".join(line))

        # Fetch nerd font glyphs
        try:
            with urlopen(
                "https://raw.githubusercontent.com/ryanoasis/nerd-fonts/refs/heads/master/glyphnames.json",
                timeout=30,
            ) as f:
                glyphs = json.load(f)
        except (URLError, OSError, json.JSONDecodeError) as exc:
            fail_command(f"failed to fetch nerd font glyph data: {exc}")

        buckets = {}
        for name, glyph in glyphs.items():
            if name == "METADATA":
                continue

            unicode = glyph["char"]
            if unicode not in buckets:
                buckets[unicode] = []
            buckets[unicode].append(f"nf-{name}")

        for glyph, names in buckets.items():
            data.append(f"{glyph}  {' '.join(names)}")

        # Write to user XDG data directory (never into package installation directory)
        atomic_write(get_user_emojis_path(), "\n".join(data))
