import os
import shutil
import subprocess

from helysium.utils.dots.manifest import Manifest
from helysium.utils.dots.packages import PackageInstaller
from helysium.utils.dots.source import DotsSource
from helysium.utils.io import confirm, info, log, warn
from helysium.utils.paths import dots_dir


def build_local_packages(installer: PackageInstaller, source: DotsSource, paths: list[str]) -> dict[str, list[str]]:
    """Build and install each local PKGBUILD dir, returning {path: installed package names}."""

    built: dict[str, list[str]] = {}
    for path in paths:
        directory = source.working_path(path)
        if not directory.is_dir():
            warn(f"missing in repo, skipping: {path}")
            continue
        log(f"Building {path}...")
        names = installer.build_install(directory)
        if names:
            built[path] = names
    return built


def _sanitize_for_display(text: str) -> str:
    """Escape control characters and ANSI sequences for safe terminal display."""
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if code < 0x20 or 0x7F <= code <= 0x9F or not ch.isprintable():
            if ch == "\n":
                out.append("\\n")
            elif ch == "\r":
                out.append("\\r")
            elif ch == "\t":
                out.append("\\t")
            elif code < 0x100:
                out.append(f"\\x{code:02x}")
            else:
                out.append(ch.encode("unicode_escape").decode("ascii"))
        else:
            out.append(ch)
    return "".join(out)


def _invalidate_sudo_ticket() -> bool:
    """Invalidate any cached sudo authentication ticket without prompting.

    Returns True if sudo is not installed or if `sudo -k` succeeded, False otherwise.
    """
    if shutil.which("sudo") is None:
        return True
    try:
        result = subprocess.run(
            ["sudo", "-k"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return result.returncode == 0
    except OSError:
        return False


def run_hooks(manifest: Manifest, kind: str) -> None:
    """Run the global + enabled components' hooks of the given kind (e.g. "post_install")."""

    if isinstance(manifest, Manifest):
        hooks = manifest.enabled_hooks_with_origin(kind)
    else:
        hooks = [("manifest", h) for h in manifest.enabled_hooks(kind)]

    if not hooks:
        return

    print()
    log(f"Running {kind.replace('_', '-')} hooks...")
    env = {**os.environ, "HELYSIUM_DOTS": str(dots_dir)}
    for origin, hook in hooks:
        safe_origin = _sanitize_for_display(origin)
        safe_hook = _sanitize_for_display(hook)
        info(f"Hook [{kind}] ({safe_origin}): {safe_hook}")
        if not confirm(f"Execute {kind} hook from {safe_origin}: `{safe_hook}`?", default=False):
            info(f"Skipping hook from {safe_origin}: {safe_hook}")
            continue
        if not _invalidate_sudo_ticket():
            warn(f"failed to invalidate sudo ticket; skipping hook from {safe_origin}: {safe_hook}")
            continue
        info(f"Running hook ({safe_origin}): {safe_hook}")
        result = subprocess.run(hook, shell=True, env=env)
        if result.returncode != 0:
            warn(f"hook exited with {result.returncode}")
