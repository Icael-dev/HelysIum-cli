import argparse
import sys

from helysium.subcommands import (
    clipboard,
    doctor,
    emoji,
    install,
    power,
    record,
    resizer,
    scheme,
    screenshot,
    session,
    shell,
    toggle,
    uninstall,
    update,
    wallpaper,
)
from helysium.utils.dots.manifest import Manifest
from helysium.utils.dots.packages import AUR_HELPERS
from helysium.utils.dots.source import DotsSource
from helysium.utils.paths import wallpapers_dir
from helysium.utils.scheme import get_scheme_names, scheme_variants
from helysium.utils.wallpaper import get_wallpaper


def parse_args() -> tuple[argparse.ArgumentParser, argparse.Namespace]:
    parser = argparse.ArgumentParser(prog="helysium", description="Main control script for the HelysIum dotfiles")
    parser.add_argument("-v", "--version", action="store_true", help="print the current version")

    # Add subcommand parsers
    command_parser = parser.add_subparsers(
        title="subcommands", description="valid subcommands", metavar="COMMAND", help="the subcommand to run"
    )

    # Create parser for shell opts
    shell_parser = command_parser.add_parser("shell", help="start or message the shell")
    shell_parser.set_defaults(cls=shell.Command)
    shell_parser.add_argument("message", nargs="*", help="a message to send to the shell")
    shell_parser.add_argument("-d", "--daemon", action="store_true", help="start the shell detached")
    shell_parser.add_argument("-r", "--restart", action="store_true", help="kill and restart the shell")
    shell_parser.add_argument("-s", "--show", action="store_true", help="print all shell IPC commands")
    shell_parser.add_argument("-l", "--log", action="store_true", help="print the shell log")
    shell_parser.add_argument("-k", "--kill", action="store_true", help="kill the shell")
    shell_parser.add_argument("--log-rules", metavar="RULES", help="log rules to apply")

    # Create parser for toggle opts
    toggle_parser = command_parser.add_parser("toggle", help="toggle a special workspace")
    toggle_parser.set_defaults(cls=toggle.Command)
    toggle_parser.add_argument("workspace", help="the workspace to toggle")

    # Create parser for scheme opts
    scheme_parser = command_parser.add_parser("scheme", help="manage the colour scheme")
    scheme_command_parser = scheme_parser.add_subparsers(title="subcommands")

    list_parser = scheme_command_parser.add_parser("list", help="list available schemes")
    list_parser.set_defaults(cls=scheme.List)
    list_parser.add_argument("-n", "--names", action="store_true", help="list scheme names")
    list_parser.add_argument("-f", "--flavours", action="store_true", help="list scheme flavours")
    list_parser.add_argument("-m", "--modes", action="store_true", help="list scheme modes")
    list_parser.add_argument("-v", "--variants", action="store_true", help="list scheme variants")

    get_parser = scheme_command_parser.add_parser("get", help="get scheme properties")
    get_parser.set_defaults(cls=scheme.Get)
    get_parser.add_argument("-n", "--name", action="store_true", help="print the current scheme name")
    get_parser.add_argument("-f", "--flavour", action="store_true", help="print the current scheme flavour")
    get_parser.add_argument("-m", "--mode", action="store_true", help="print the current scheme mode")
    get_parser.add_argument("-v", "--variant", action="store_true", help="print the current scheme variant")

    set_parser = scheme_command_parser.add_parser("set", help="set the current scheme")
    set_parser.set_defaults(cls=scheme.Set)
    set_parser.add_argument("--notify", action="store_true", help="send a notification on error")
    set_parser.add_argument("-r", "--random", action="store_true", help="switch to a random scheme")
    set_parser.add_argument("-n", "--name", choices=get_scheme_names(), help="the name of the scheme to switch to")
    set_parser.add_argument("-f", "--flavour", help="the flavour to switch to")
    set_parser.add_argument("-m", "--mode", choices=["dark", "light"], help="the mode to switch to")
    set_parser.add_argument("-v", "--variant", choices=scheme_variants, help="the variant to switch to")

    # Create parser for screenshot opts
    screenshot_parser = command_parser.add_parser("screenshot", help="take a screenshot")
    screenshot_parser.set_defaults(cls=screenshot.Command)
    screenshot_parser.add_argument("-r", "--region", nargs="?", const="slurp", help="take a screenshot of a region")
    screenshot_parser.add_argument(
        "-f", "--freeze", action="store_true", help="freeze the screen while selecting a region"
    )

    # Create parser for record opts
    record_parser = command_parser.add_parser("record", help="manage screen recording")
    record_parser.set_defaults(cls=record.Command)
    record_parser.add_argument(
        "action",
        nargs="?",
        choices=["start", "stop", "pause", "resume", "status"],
        default=None,
        help="explicit recorder action (omit for legacy toggle)",
    )
    record_parser.add_argument("-r", "--region", nargs="?", const="slurp", help="record a region")
    record_parser.add_argument("-s", "--sound", action="store_true", help="record audio")
    record_parser.add_argument("-p", "--pause", action="store_true", help="pause/resume the recording")
    record_parser.add_argument("-c", "--clipboard", action="store_true", help="copy recording path to clipboard")
    record_parser.add_argument("--json", action="store_true", help="output machine-readable JSON status")
    record_parser.add_argument("--clear-error", action="store_true", help="clear persisted recorder error on status")

    # Create parser for clipboard opts
    clipboard_parser = command_parser.add_parser("clipboard", help="open clipboard history")
    clipboard_parser.set_defaults(cls=clipboard.Command)
    clipboard_parser.add_argument("-d", "--delete", action="store_true", help="delete from clipboard history")

    # Create parser for emoji opts
    emoji_parser = command_parser.add_parser("emoji", help="emoji/glyph utilities")
    emoji_parser.set_defaults(cls=emoji.Command)
    emoji_parser.add_argument("-p", "--picker", action="store_true", help="open the emoji/glyph picker")
    emoji_parser.add_argument("-f", "--fetch", action="store_true", help="fetch emoji/glyph data from remote")

    # Create parser for wallpaper opts
    wallpaper_parser = command_parser.add_parser("wallpaper", help="manage the wallpaper")
    wallpaper_parser.set_defaults(cls=wallpaper.Command)
    wallpaper_parser.add_argument(
        "-p", "--print", nargs="?", const=get_wallpaper(), metavar="PATH", help="print the scheme for a wallpaper"
    )
    wallpaper_parser.add_argument(
        "-r", "--random", nargs="?", const=wallpapers_dir, metavar="DIR", help="switch to a random wallpaper"
    )
    wallpaper_parser.add_argument("-f", "--file", help="the path to the wallpaper to switch to")
    wallpaper_parser.add_argument("-n", "--no-filter", action="store_true", help="do not filter by size")
    wallpaper_parser.add_argument(
        "-t",
        "--threshold",
        type=float,
        default=0.8,
        help="the minimum percentage of the largest monitor size the image must be greater than to be selected",
    )
    wallpaper_parser.add_argument(
        "-N",
        "--no-smart",
        action="store_true",
        help="do not automatically change the scheme mode based on wallpaper colour",
    )

    # Create parser for resizer opts
    resizer_parser = command_parser.add_parser("resizer", help="window resizer daemon")
    resizer_parser.set_defaults(cls=resizer.Command)
    resizer_parser.add_argument("-d", "--daemon", action="store_true", help="start the resizer daemon")
    resizer_parser.add_argument(
        "pattern",
        nargs="?",
        help="pattern to match against windows ('active' for current window only, 'pip' for quick pip mode)",
    )
    resizer_parser.add_argument(
        "match_type",
        nargs="?",
        metavar="match_type",
        choices=["titleContains", "titleExact", "titleRegex", "initialTitle"],
        help="type of pattern matching (titleContains,titleExact,titleRegex,initialTitle)",
    )
    resizer_parser.add_argument("width", nargs="?", help="width to resize to")
    resizer_parser.add_argument("height", nargs="?", help="height to resize to")
    resizer_parser.add_argument("actions", nargs="?", help="comma-separated actions to apply (float,center,pip)")

    # Create parser for install opts
    install_parser = command_parser.add_parser(
        "install",
        help="install the HelysIum dotfiles",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    install_parser.set_defaults(cls=install.Command)
    install_parser.add_argument("--aur-helper", choices=AUR_HELPERS, help="the AUR helper to use")
    install_parser.add_argument(
        "--enable-components", metavar="LIST", help="comma-separated list of components to enable"
    )
    install_parser.add_argument(
        "--disable-components", metavar="LIST", help="comma-separated list of components to disable"
    )
    install_parser.add_argument(
        "--no-packages",
        action="store_true",
        help="deploy dotfiles only without installing system packages",
    )
    install_parser.add_argument(
        "--no-hooks",
        action="store_true",
        help="do not run post-package or post-install hooks",
    )
    install_parser.add_argument("--noconfirm", action="store_true", help="use defaults for all prompts")
    _set_install_epilog(install_parser)

    # Create parser for update opts
    update_parser = command_parser.add_parser("update", help="update the HelysIum dotfiles")
    update_parser.set_defaults(cls=update.Command)
    update_parser.add_argument("--aur-helper", choices=AUR_HELPERS, help="the AUR helper to use")
    update_pkg_group = update_parser.add_mutually_exclusive_group()
    update_pkg_group.add_argument(
        "--packages",
        action="store_true",
        help="also update and sync system packages",
    )
    update_pkg_group.add_argument(
        "--no-packages",
        action="store_true",
        help="update dotfiles only without package operations",
    )
    update_parser.add_argument(
        "--no-hooks",
        action="store_true",
        help="do not run post-update hooks",
    )
    update_parser.add_argument("--noconfirm", action="store_true", help="use defaults for all prompts")

    # Create parser for uninstall opts
    uninstall_parser = command_parser.add_parser(
        "uninstall",
        help="safely uninstall HelysIum components or packages",
    )
    uninstall_parser.set_defaults(cls=uninstall.Command)
    uninstall_target = uninstall_parser.add_mutually_exclusive_group()
    uninstall_target.add_argument(
        "--component",
        action="append",
        metavar="NAME",
        help="component to uninstall (may be passed multiple times)",
    )
    uninstall_target.add_argument(
        "--all",
        action="store_true",
        help="uninstall all HelysIum-tracked non-shared packages",
    )
    uninstall_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="preview packages that would be removed without making changes",
    )
    uninstall_parser.add_argument("--aur-helper", choices=AUR_HELPERS, help="the AUR helper to use")
    uninstall_parser.add_argument("--noconfirm", action="store_true", help="do not prompt interactively")

    # Create parser for doctor opts
    doctor_parser = command_parser.add_parser(
        "doctor",
        help="diagnose the HelysIum environment, dependencies, and configuration",
    )
    doctor_parser.set_defaults(cls=doctor.Command)

    # Create parser for power opts
    power_parser = command_parser.add_parser("power", help="manage system power state")
    power_command_parser = power_parser.add_subparsers(
        title="subcommands",
        dest="power_action",
        metavar="ACTION",
        help="the power action to perform",
    )
    for action_name, action_help in (
        ("suspend", "suspend the system to RAM"),
        ("hibernate", "hibernate the system to disk"),
        ("suspend-then-hibernate", "suspend the system to RAM, then hibernate to disk"),
        ("shutdown", "power off the system"),
        ("reboot", "reboot the system"),
    ):
        action_parser = power_command_parser.add_parser(action_name, help=action_help)
        action_parser.set_defaults(cls=power.Command, power_action=action_name)
        action_parser.add_argument(
            "-y",
            "--yes",
            action="store_true",
            help=f"confirm {action_name} without prompting",
        )

    # Create parser for session opts
    session_parser = command_parser.add_parser("session", help="manage the current user session")
    session_command_parser = session_parser.add_subparsers(
        title="subcommands",
        dest="session_action",
        metavar="ACTION",
        help="the session action to perform",
    )
    lock_parser = session_command_parser.add_parser("lock", help="lock the current graphical session")
    lock_parser.set_defaults(cls=session.Command, session_action="lock")

    logout_parser = session_command_parser.add_parser("logout", help="terminate the current user session")
    logout_parser.set_defaults(cls=session.Command, session_action="logout")
    logout_parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="confirm logout without prompting",
    )

    return parser, parser.parse_args()


def _set_install_epilog(install_parser: argparse.ArgumentParser) -> None:
    """Add locally available components to the install help epilog without network access."""

    if len(sys.argv) > 1 and sys.argv[1] == "install":
        manifest = _load_local_install_manifest()
        if manifest is not None and manifest.components:
            install_parser.epilog = _components_epilog(manifest)
        else:
            install_parser.epilog = (
                "available components: dotfiles repository not yet cloned locally; "
                "run 'helysium install' to fetch it."
            )


def _load_local_install_manifest() -> Manifest | None:
    """Read manifest.toml only if the dots repository is already present locally.

    Never calls DotsSource.ensure(), git clone, or git fetch.
    """
    source = DotsSource()
    if not source.exists():
        return None
    try:
        local_manifest = source.working_path("manifest.toml")
        if local_manifest.is_file():
            return Manifest.parse(local_manifest.read_text(encoding="utf-8"))
        for ref in (source.remote_ref, "HEAD"):
            if source.has_rev(ref):
                return source.manifest_at(ref)
        return None
    except Exception:
        return None


def _components_epilog(manifest: Manifest) -> str:
    def e(*v: int) -> str:
        return f"\033[{';'.join(str(c) for c in v)}m"

    def b(c: int) -> str:
        return e(1, c)

    reset = e(0)

    width = max(len(name) for name in manifest.components)
    lines = [f"{b(34)}available components (for --enable-components / --disable-components):{reset}"]
    for name, comp in manifest.components.items():
        lines.append(f"  {b(32)}{name:<{width}}{reset}\t{'(default)' if comp.default else '(off)'}")
    return "\n".join(lines)
