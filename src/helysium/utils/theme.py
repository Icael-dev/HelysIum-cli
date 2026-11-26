import fcntl
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

from helysium.utils.colour import get_dynamic_colours
from helysium.utils.deps import check_optional_binary
from helysium.utils.hypr import is_lua_config
from helysium.utils.io import log_exception, warn
from helysium.utils.paths import (
    atomic_write,
    c_state_dir,
    config_dir,
    data_dir,
    get_config,
    templates_dir,
    theme_dir,
    user_templates_dir,
)
from helysium.utils.scheme import get_scheme


def gen_conf(colours: dict[str, str]) -> str:
    conf = ""
    for name, colour in colours.items():
        conf += f"${name} = {colour}\n"
    return conf


def gen_lua(colours: dict[str, str]) -> str:
    lua = "return {\n"
    for name, colour in colours.items():
        lua += f'  {name} = "{colour}",\n'
    lua += "}"
    return lua


def gen_scss(colours: dict[str, str]) -> str:
    scss = ""
    for name, colour in colours.items():
        scss += f"${name}: #{colour};\n"
    return scss


def gen_replace(colours: dict[str, str], template: Path, hash: bool = False) -> str:
    new_template = template.read_text()
    for name, colour in colours.items():
        new_template = new_template.replace(f"{{{{ ${name} }}}}", f"#{colour}" if hash else colour)
    return new_template


def gen_replace_dynamic(colours: dict[str, str], template: Path, mode: str) -> str:
    def fill_colour(match: re.Match) -> str:
        data = match.group(1).strip().split(".")
        if len(data) != 2:
            return match.group()
        col, form = data
        if col not in colours_dyn or not hasattr(colours_dyn[col], form):
            return match.group()
        return str(getattr(colours_dyn[col], form))

    # match atomic {{ . }} pairs
    dotField = r"\{\{((?:(?!\{\{|\}\}).)*)\}\}"

    # match {{ mode }}
    modeField = r"\{\{\s*mode\s*\}\}"

    colours_dyn = get_dynamic_colours(colours)
    template_content = template.read_text()

    template_filled = re.sub(dotField, fill_colour, template_content)
    template_filled = re.sub(modeField, mode, template_filled)

    return template_filled


_HEX_COLOUR_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")
_ANSI_SEQUENCES_RE = re.compile(
    r"^(?:\x1b\][0-9]+(?:;[0-9]+)*;rgb:[0-9a-fA-F]{2}/[0-9a-fA-F]{2}/[0-9a-fA-F]{2}\x1b\\)+$"
)
_DEFAULT_DISABLED_THEME_KEYS = frozenset({"enableChromium"})
_DISCORD_CLIENTS = ("Equicord", "Vencord", "BetterDiscord", "equibop", "vesktop", "legcord")
_PAPIRUS_OVERLAY_STAMP = ".helysium-overlay-stamp"
_PAPIRUS_TX_JOURNAL = ".helysium-papirus-tx.json"
_PAPIRUS_VARIANTS = ("Papirus", "Papirus-Dark", "Papirus-Light")
_PAPIRUS_COPIED_PLACE_SIZES = frozenset({"22x22", "24x24", "32x32", "48x48", "64x64"})
_SYSTEM_ICONS_ROOT = Path("/usr/share/icons")


def format_gvariant_string(value: str) -> str:
    """Validate and serialize a Python string as a GVariant string literal for dconf."""
    if not isinstance(value, str):
        raise ValueError(f"Expected string for GVariant serialization, got {type(value).__name__}")

    out: list[str] = ["'"]
    for ch in value:
        cp = ord(ch)
        if cp < 0x20 or (0x7F <= cp <= 0x9F) or (0xD800 <= cp <= 0xDFFF) or cp > 0x10FFFF:
            raise ValueError(f"Invalid control or Unicode code point in GVariant string: U+{cp:04X}")
        if ch in ("\\", "'"):
            out.append("\\")
        out.append(ch)
    out.append("'")
    return "".join(out)


def _dconf_write(key: str, value: str) -> None:
    formatted = format_gvariant_string(value)
    if not check_optional_binary("dconf", purpose=f"update dconf key {key}"):
        return
    subprocess.run(["dconf", "write", key, formatted], check=False)


def validate_hex_colour(colour: str) -> str:
    """Validate a 6-digit hex colour ('RRGGBB' or '#RRGGBB') and return 'RRGGBB'."""
    if not isinstance(colour, str):
        raise ValueError(f"Expected hex colour string, got {type(colour).__name__}")
    match = _HEX_COLOUR_RE.fullmatch(colour.strip())
    if not match:
        raise ValueError(f"Invalid hex colour: {colour!r}")
    return match.group(1)


def hex_to_ansi(c: str, *i: int) -> str:
    """Hex to ANSI sequence (e.g. ffffff, 11 -> \x1b]11;rgb:ff/ff/ff\x1b\\)"""
    c = validate_hex_colour(c)
    if not i or not all(isinstance(code, int) and not isinstance(code, bool) and code >= 0 for code in i):
        raise ValueError(f"Invalid ANSI sequence indices: {i!r}")
    return f"\x1b]{';'.join(map(str, i))};rgb:{c[0:2]}/{c[2:4]}/{c[4:6]}\x1b\\"


def gen_sequences(colours: dict[str, str]) -> str:
    """
    10: foreground
    11: background
    12: cursor
    17: selection
    4:
        0 - 7: normal colours
        8 - 15: bright colours
        16+: 256 colours
    """
    return (
        hex_to_ansi(colours["onSurface"], 10)
        + hex_to_ansi(colours["surface"], 11)
        + hex_to_ansi(colours["secondary"], 12)
        + hex_to_ansi(colours["secondary"], 17)
        + hex_to_ansi(colours["term0"], 4, 0)
        + hex_to_ansi(colours["term1"], 4, 1)
        + hex_to_ansi(colours["term2"], 4, 2)
        + hex_to_ansi(colours["term3"], 4, 3)
        + hex_to_ansi(colours["term4"], 4, 4)
        + hex_to_ansi(colours["term5"], 4, 5)
        + hex_to_ansi(colours["term6"], 4, 6)
        + hex_to_ansi(colours["term7"], 4, 7)
        + hex_to_ansi(colours["term8"], 4, 8)
        + hex_to_ansi(colours["term9"], 4, 9)
        + hex_to_ansi(colours["term10"], 4, 10)
        + hex_to_ansi(colours["term11"], 4, 11)
        + hex_to_ansi(colours["term12"], 4, 12)
        + hex_to_ansi(colours["term13"], 4, 13)
        + hex_to_ansi(colours["term14"], 4, 14)
        + hex_to_ansi(colours["term15"], 4, 15)
        + hex_to_ansi(colours["primary"], 4, 16)
        + hex_to_ansi(colours["secondary"], 4, 17)
        + hex_to_ansi(colours["tertiary"], 4, 18)
    )


@log_exception
def apply_terms(sequences: str) -> None:
    if not isinstance(sequences, str) or not _ANSI_SEQUENCES_RE.fullmatch(sequences):
        raise ValueError("Invalid ANSI colour sequences; refusing to write to terminal devices")

    state = c_state_dir / "sequences.txt"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(sequences)

    pts_path = Path("/dev/pts")
    for pt in pts_path.iterdir():
        if pt.name.isdigit():
            try:
                # Use non-blocking write with timeout to prevent hangs
                import os

                fd = os.open(str(pt), os.O_WRONLY | os.O_NONBLOCK | os.O_NOCTTY)
                try:
                    os.write(fd, sequences.encode())
                finally:
                    os.close(fd)
            except (PermissionError, OSError, BlockingIOError):
                # Skip terminals that are busy, closed, or inaccessible
                pass


@log_exception
def apply_hypr(conf: str) -> None:
    ext = "lua" if is_lua_config() else "conf"
    atomic_write(config_dir / f"hypr/scheme/current.{ext}", conf)


@log_exception
def apply_discord(scss: str) -> None:
    installed_clients = [client for client in _DISCORD_CLIENTS if (config_dir / client).is_dir()]
    if not installed_clients:
        return

    if not check_optional_binary("sass", purpose="Discord theme compilation"):
        return

    with tempfile.TemporaryDirectory("w") as tmp_dir:
        (Path(tmp_dir) / "_colours.scss").write_text(scss)
        conf = subprocess.check_output(["sass", "-I", tmp_dir, templates_dir / "discord.scss"], text=True)

    for client in installed_clients:
        atomic_write(config_dir / client / "themes/helysium.theme.css", conf)


@log_exception
def apply_pandora(colours: dict[str, str], mode: str) -> None:
    template = gen_replace(colours, templates_dir / "pandora.json", hash=True)
    template = template.replace("{{ $mode }}", mode)
    atomic_write(data_dir / "PandoraLauncher/themes/helysium.json", template)


@log_exception
def apply_spicetify(colours: dict[str, str], mode: str) -> None:
    template = gen_replace(colours, templates_dir / f"spicetify-{mode}.ini")
    atomic_write(config_dir / "spicetify/Themes/helysium/color.ini", template)


@log_exception
def apply_fuzzel(colours: dict[str, str]) -> None:
    template = gen_replace(colours, templates_dir / "fuzzel.ini")
    atomic_write(config_dir / "fuzzel/fuzzel.ini", template)


@log_exception
def apply_btop(colours: dict[str, str]) -> None:
    template = gen_replace(colours, templates_dir / "btop.theme", hash=True)
    atomic_write(config_dir / "btop/themes/helysium.theme", template)
    if check_optional_binary("killall", purpose="btop live theme reload"):
        subprocess.run(["killall", "-USR2", "btop"], stderr=subprocess.DEVNULL, check=False)


@log_exception
def apply_nvtop(colours: dict[str, str]) -> None:
    template = gen_replace(colours, templates_dir / "nvtop.colors", hash=True)
    atomic_write(config_dir / "nvtop/nvtop.colors", template)


@log_exception
def apply_htop(colours: dict[str, str]) -> None:
    template = gen_replace(colours, templates_dir / "htop.theme", hash=True)
    atomic_write(config_dir / "htop/htoprc", template)
    if check_optional_binary("killall", purpose="htop live theme reload"):
        subprocess.run(["killall", "-USR2", "htop"], stderr=subprocess.DEVNULL, check=False)


def _compute_system_papirus_stamp(system_icons_root: Path) -> str | None:
    index_file = system_icons_root / "Papirus" / "index.theme"
    places_dir = system_icons_root / "Papirus" / "48x48" / "places"
    try:
        index_st = index_file.stat()
        places_st = places_dir.stat()
    except OSError:
        return None
    if not index_file.is_file() or not places_dir.is_dir():
        return None
    return f"{int(index_st.st_mtime)}:{index_st.st_size}:{int(places_st.st_mtime)}"


def _copy_places_directory(src_places: Path, dst_places: Path) -> None:
    dst_places.mkdir(parents=True, exist_ok=True)
    with os.scandir(src_places) as it:
        for entry in it:
            dst_entry = dst_places / entry.name
            if entry.is_symlink():
                os.symlink(os.readlink(entry.path), dst_entry)
            elif entry.is_file(follow_symlinks=False):
                shutil.copy2(entry.path, dst_entry)


def _build_papirus_variant_overlay(variant: str, user_icons_root: Path, system_icons_root: Path) -> None:
    sys_variant = system_icons_root / variant
    sys_index = sys_variant / "index.theme"
    if not sys_index.is_file():
        return

    user_variant = user_icons_root / variant
    user_variant.mkdir(parents=True, exist_ok=True)
    shutil.copy2(sys_index, user_variant / "index.theme")

    with os.scandir(sys_variant) as level1:
        for e1 in level1:
            if e1.name in ("index.theme", "icon-theme.cache"):
                continue
            dst1 = user_variant / e1.name
            if e1.is_symlink():
                os.symlink(os.readlink(e1.path), dst1)
                continue
            if not e1.is_dir(follow_symlinks=False):
                continue

            dst1.mkdir(parents=True, exist_ok=True)
            with os.scandir(e1.path) as level2:
                for e2 in level2:
                    dst2 = dst1 / e2.name
                    if e2.is_symlink():
                        os.symlink(os.readlink(e2.path), dst2)
                    elif e2.is_dir(follow_symlinks=False):
                        if variant == "Papirus" and e1.name in _PAPIRUS_COPIED_PLACE_SIZES and e2.name == "places":
                            _copy_places_directory(Path(e2.path), dst2)
                        else:
                            os.symlink(e2.path, dst2)


def _has_pending_papirus_transaction(icons_root: Path) -> bool:
    """Return True if a HelysIum-lib transaction journal exists (or cannot be safely inspected)."""
    tx_path = icons_root / _PAPIRUS_TX_JOURNAL
    try:
        st = os.lstat(tx_path)
    except FileNotFoundError:
        return False
    except OSError:
        warn(
            "refusing Papirus overlay update: unable to inspect transaction journal; "
            "interrupted Papirus transactions must be recovered by HelysIum-lib"
        )
        return True

    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        warn(
            "refusing Papirus overlay update: unsafe or non-regular transaction journal present; "
            "interrupted Papirus transactions must be recovered by HelysIum-lib"
        )
        return True

    warn(
        "refusing Papirus overlay update: interrupted Papirus transaction journal "
        f"({_PAPIRUS_TX_JOURNAL}) present; recovery must be handled by HelysIum-lib"
    )
    return True


def _read_safe_regular_stamp(stamp_path: Path) -> str | None:
    """Read a regular, non-symlink overlay stamp file without following symlinks."""
    try:
        st = os.lstat(stamp_path)
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None
    try:
        content = stamp_path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return content or None


def ensure_papirus_user_overlay(
    user_icons_root: Path | None = None,
    system_icons_root: Path = _SYSTEM_ICONS_ROOT,
) -> bool:
    """Create or refresh a user-space 2-level XDG Papirus overlay without root privileges."""
    icons_root = user_icons_root if user_icons_root is not None else data_dir / "icons"
    expected_stamp = _compute_system_papirus_stamp(system_icons_root)
    if expected_stamp is None:
        return False

    try:
        root_st = os.lstat(icons_root)
    except FileNotFoundError:
        root_st = None
    except OSError:
        return False

    if root_st is not None:
        if stat.S_ISLNK(root_st.st_mode) or not stat.S_ISDIR(root_st.st_mode):
            return False
        if _has_pending_papirus_transaction(icons_root):
            return False

    present_variants: list[str] = []
    missing_variants: list[str] = []
    variant_stamps: dict[str, str] = {}

    for variant in _PAPIRUS_VARIANTS:
        variant_dir = icons_root / variant
        try:
            vst = os.lstat(variant_dir)
        except FileNotFoundError:
            missing_variants.append(variant)
            continue
        except OSError:
            return False

        if stat.S_ISLNK(vst.st_mode) or not stat.S_ISDIR(vst.st_mode):
            return False

        present_variants.append(variant)
        stamp_val = _read_safe_regular_stamp(variant_dir / _PAPIRUS_OVERLAY_STAMP)
        if stamp_val is None:
            # Never overwrite or delete a pre-existing user-customized Papirus theme without our stamp.
            return False
        variant_stamps[variant] = stamp_val

    user_papirus_dir = icons_root / "Papirus"
    test_folder_svg = user_papirus_dir / "48x48" / "places" / "folder.svg"

    if present_variants:
        # Partial overlay (some variants missing) -> refuse without destroying existing data.
        if missing_variants:
            warn(
                "refusing Papirus overlay update: incomplete overlay state "
                f"(missing {', '.join(missing_variants)}); refusing to overwrite"
            )
            return False

        # Inconsistent stamps across the three variants -> refuse without destroying existing data.
        unique_stamps = set(variant_stamps.values())
        if len(unique_stamps) != 1:
            warn("refusing Papirus overlay update: inconsistent overlay stamps across Papirus variants")
            return False

        # All 3 variants exist with identical stamps: check if already up-to-date and structurally valid.
        common_stamp = next(iter(unique_stamps))
        if common_stamp == expected_stamp:
            for variant in _PAPIRUS_VARIANTS:
                idx = icons_root / variant / "index.theme"
                try:
                    idx_st = os.lstat(idx)
                except OSError:
                    return False
                if stat.S_ISLNK(idx_st.st_mode) or not stat.S_ISREG(idx_st.st_mode):
                    return False
            if os.access(test_folder_svg, os.W_OK):
                return True

    try:
        icons_root.mkdir(parents=True, exist_ok=True)
        for variant in _PAPIRUS_VARIANTS:
            variant_dir = icons_root / variant
            if variant_dir.exists():
                shutil.rmtree(variant_dir)

        for variant in _PAPIRUS_VARIANTS:
            _build_papirus_variant_overlay(variant, icons_root, system_icons_root)
            if (icons_root / variant).is_dir():
                atomic_write(icons_root / variant / _PAPIRUS_OVERLAY_STAMP, f"{expected_stamp}\n")
    except OSError:
        return False

    return all((icons_root / v / _PAPIRUS_OVERLAY_STAMP).is_file() for v in _PAPIRUS_VARIANTS) and os.access(
        test_folder_svg, os.W_OK
    )


def sync_papirus_colors(
    hex_color: str,
    user_icons_root: Path | None = None,
    system_icons_root: Path = _SYSTEM_ICONS_ROOT,
) -> None:
    """Sync Papirus folder icon colors in user space using hue/saturation analysis."""
    if shutil.which("papirus-folders") is None:
        return

    try:
        clean_hex = validate_hex_colour(hex_color)
    except ValueError:
        return

    icons_root = user_icons_root if user_icons_root is not None else data_dir / "icons"
    if not ensure_papirus_user_overlay(icons_root, system_icons_root):
        return

    r = int(clean_hex[0:2], 16)
    g = int(clean_hex[2:4], 16)
    b = int(clean_hex[4:6], 16)

    # Brightness and saturation
    max_val = max(r, g, b)
    min_val = min(r, g, b)
    brightness = max_val
    saturation = 0 if max_val == 0 else ((max_val - min_val) * 100) // max_val

    # Low saturation = grayscale
    if saturation < 20:
        if brightness < 85:
            color = "black"
        elif brightness < 170:
            color = "grey"
        else:
            color = "white"
    # Medium-low saturation with high brightness = pale variants
    elif saturation < 60 and brightness > 180:
        use_pale = True
        color = _determine_hue_color(r, g, b, brightness, use_pale)
    else:
        color = _determine_hue_color(r, g, b, brightness, False)

    try:
        subprocess.Popen(
            ["papirus-folders", "-t", str(icons_root / "Papirus"), "-C", color, "-u"],
            stderr=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception:
        pass


def _determine_hue_color(r: int, g: int, b: int, brightness: int, use_pale: bool) -> str:
    if b > r and b > g:
        # Blue dominant
        r_ratio = (r * 100) // b if b > 0 else 0
        g_ratio = (g * 100) // b if b > 0 else 0
        rg_diff = abs(r - g)

        if r_ratio > 70 and g_ratio > 70:
            # Both R and G high relative to B = light blue/periwinkle
            if rg_diff < 15:
                return "blue"
            elif r > g:
                return "violet"
            else:
                return "cyan"
        elif r_ratio > 60 and r > g:
            return "violet"
        elif g_ratio > 60 and g > r:
            return "cyan"
        else:
            return "blue"
    elif r > g and r > b:
        # Red dominant
        if g > b + 30:
            # Orange/yellow-ish/brown
            rg_ratio = (g * 100) // r if r > 0 else 0
            if use_pale:
                if rg_ratio > 70 and brightness < 220:
                    return "palebrown"
                else:
                    return "paleorange"
            else:
                if rg_ratio > 70 and brightness < 180:
                    return "brown"
                else:
                    return "orange"
        elif b > g + 20:
            return "pink"
        else:
            return "pink" if use_pale else "red"
    elif g > r and g > b:
        # Green dominant
        if r > b + 30:
            return "yellow"
        else:
            return "green"
    else:
        return "grey"


@log_exception
def apply_gtk(colours: dict[str, str], mode: str, icon_theme: str | None = None) -> None:
    gtk_template = gen_replace(colours, templates_dir / "gtk.css", hash=True)
    thunar_template = gen_replace(colours, templates_dir / "thunar.css", hash=True)

    for gtk_version in ["gtk-3.0", "gtk-4.0"]:
        gtk_config_dir = config_dir / gtk_version
        atomic_write(gtk_config_dir / "gtk.css", gtk_template)
        atomic_write(gtk_config_dir / "thunar.css", thunar_template)

    if check_optional_binary("dconf", purpose="GTK dconf settings update"):
        _dconf_write("/org/gnome/desktop/interface/gtk-theme", "adw-gtk3-dark")
        _dconf_write("/org/gnome/desktop/interface/color-scheme", f"prefer-{mode}")
        gtk_icon_theme = icon_theme if icon_theme is not None else f"Papirus-{mode.capitalize()}"
        _dconf_write("/org/gnome/desktop/interface/icon-theme", gtk_icon_theme)

    sync_papirus_colors(colours["primary"])


@log_exception
def apply_qt(colours: dict[str, str], mode: str, icon_theme: str | None = None) -> None:
    colours = gen_replace(colours, templates_dir / f"qt{mode}.colors", hash=True)
    atomic_write(config_dir / "qtengine/helysium.colors", colours)

    config = (templates_dir / "qtengine.json").read_text()
    config = config.replace("{{ $mode }}", mode.capitalize())
    if icon_theme is not None:
        config = config.replace(f'"iconTheme": "Papirus-{mode.capitalize()}"', f'"iconTheme": "{icon_theme}"')
    atomic_write(config_dir / "qtengine/config.json", config)


@log_exception
def apply_warp(colours: dict[str, str], mode: str) -> None:
    warp_mode = "darker" if mode == "dark" else "lighter"

    template = gen_replace(colours, templates_dir / "warp.yaml", hash=True)
    template = template.replace("{{ $warp_mode }}", warp_mode)
    atomic_write(data_dir / "warp-terminal/themes/helysium.yaml", template)


@log_exception
def apply_chromium(colours: dict[str, str]) -> None:
    """No-op kept for backwards compatibility.

    Writing browser enterprise policies with elevated privileges has been
    removed for security reasons. Depending on their version and user
    configuration, some browsers may follow the desktop colour scheme exposed
    via dconf or XDG Desktop Portal, but automatic theme synchronisation is
    not guaranteed.
    """
    _ = colours
    return


def apply_zed(colours: dict[str, str], mode: str) -> None:
    theme_path = config_dir / "zed/themes/helysium.json"
    # Zed's file watcher does not detect changes through symlinks,
    # so resolve to a regular file before writing
    if theme_path.is_symlink():
        theme_path.unlink()

    content = gen_replace_dynamic(colours, templates_dir / "zed.json", mode)
    atomic_write(theme_path, content)


@log_exception
def apply_cava(colours: dict[str, str]) -> None:
    template = gen_replace(colours, templates_dir / "cava.conf", hash=True)
    atomic_write(config_dir / "cava/config", template)
    if check_optional_binary("killall", purpose="cava live theme reload"):
        subprocess.run(["killall", "-USR2", "cava"], stderr=subprocess.DEVNULL, check=False)


@log_exception
def apply_user_templates(colours: dict[str, str], mode: str) -> None:
    if not user_templates_dir.is_dir():
        return

    for file in user_templates_dir.iterdir():
        if file.is_file():
            content = gen_replace_dynamic(colours, file, mode)
            atomic_write(theme_dir / file.name, content)


def apply_colours(colours: dict[str, str], mode: str) -> None:
    # Use file-based lock to prevent concurrent theme changes
    lock_file = c_state_dir / "theme.lock"
    c_state_dir.mkdir(parents=True, exist_ok=True)

    try:
        with open(lock_file, "w") as lock_fd:
            try:
                fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return

            cfg = get_config().get("theme", {})

            def check(key: str) -> bool:
                if key in cfg:
                    return bool(cfg[key])
                return key not in _DEFAULT_DISABLED_THEME_KEYS

            if check("enableTerm"):
                apply_terms(gen_sequences(colours))
            if check("enableHypr"):
                apply_hypr(gen_lua(colours) if is_lua_config() else gen_conf(colours))
            if check("enableDiscord"):
                apply_discord(gen_scss(colours))
            if check("enableSpicetify"):
                apply_spicetify(colours, mode)
            if check("enablePandora"):
                apply_pandora(colours, mode)
            if check("enableFuzzel"):
                apply_fuzzel(colours)
            if check("enableBtop"):
                apply_btop(colours)
            if check("enableNvtop"):
                apply_nvtop(colours)
            if check("enableHtop"):
                apply_htop(colours)
            icon_theme = cfg.get(f"iconTheme{mode.capitalize()}") or cfg.get("iconTheme")
            if check("enableGtk"):
                apply_gtk(colours, mode, icon_theme)
            if check("enableQt"):
                apply_qt(colours, mode, icon_theme)
            if check("enableWarp"):
                apply_warp(colours, mode)
            if check("enableChromium"):
                apply_chromium(colours)
            if check("enableZed"):
                apply_zed(colours, mode)
            if check("enableCava"):
                apply_cava(colours)
            apply_user_templates(colours, mode)

            if post_hook := cfg.get("postHook"):
                scheme = get_scheme()
                subprocess.run(
                    post_hook,
                    shell=True,
                    env={
                        **os.environ,
                        "SCHEME_NAME": scheme.name,
                        "SCHEME_FLAVOUR": scheme.flavour,
                        "SCHEME_MODE": scheme.mode,
                        "SCHEME_VARIANT": scheme.variant,
                        "SCHEME_COLOURS": json.dumps(scheme.colours),
                    },
                    stderr=subprocess.DEVNULL,
                )

    finally:
        try:
            lock_file.unlink()
        except FileNotFoundError:
            pass
