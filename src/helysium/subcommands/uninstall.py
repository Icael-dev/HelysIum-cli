from argparse import Namespace
from dataclasses import dataclass

from helysium.utils.dots.manifest import Manifest, ManifestError
from helysium.utils.dots.packages import PackageError, PackageInstaller
from helysium.utils.dots.source import DotsSource, SourceError
from helysium.utils.dots.state import DotsState
from helysium.utils.io import confirm, disable_input, fatal, info, log, warn

# Packages commonly shared with the base OS, desktop environment, or other apps.
# These are never removed automatically without explicit warning and confirmation.
SHARED_SYSTEM_PACKAGES: frozenset[str] = frozenset(
    {
        "bluez",
        "bluez-utils",
        "code",
        "curl",
        "dconf",
        "dolphin",
        "firefox-developer-edition",
        "git",
        "gnome-keyring",
        "hyprland",
        "jq",
        "kitty",
        "neovim",
        "networkmanager",
        "noto-fonts",
        "noto-fonts-cjk",
        "noto-fonts-emoji",
        "pipewire",
        "pipewire-alsa",
        "pipewire-audio",
        "pipewire-jack",
        "pipewire-pulse",
        "polkit-gnome",
        "psmisc",
        "wireplumber",
        "xdg-desktop-portal-gtk",
        "xdg-desktop-portal-hyprland",
        "xdg-user-dirs",
        "zed",
        "zsh",
    }
)


@dataclass(frozen=True)
class UninstallPlan:
    components: list[str]
    removable: list[tuple[str, str]]  # (manifest_name, real_pkg_name)
    shared: list[tuple[str, str]]  # (manifest_name, real_pkg_name)
    untracked: list[str]  # manifest_names not recorded in DotsState


def _load_local_manifest(source: DotsSource, state: DotsState) -> Manifest | None:
    """Read manifest.toml locally without any network operation."""
    if not source.exists():
        return None
    try:
        local_manifest = source.working_path("manifest.toml")
        if local_manifest.is_file():
            return Manifest.parse(local_manifest.read_text(encoding="utf-8"))
        for ref in (state.applied_rev, source.remote_ref, "HEAD"):
            if ref and source.has_rev(ref):
                return source.manifest_at(ref)
    except (OSError, SourceError, ManifestError):
        return None
    return None


class Command:
    args: Namespace

    def __init__(self, args: Namespace) -> None:
        self.args = args

    def run(self) -> None:
        if getattr(self.args, "noconfirm", False):
            disable_input()

        dry_run = bool(getattr(self.args, "dry_run", False))
        uninstall_all = bool(getattr(self.args, "all", False))
        requested_components: list[str] = list(getattr(self.args, "component", None) or [])

        state = DotsState.load()
        source = DotsSource()
        manifest = _load_local_manifest(source, state)

        if not uninstall_all and not requested_components:
            self._print_usage_hint(state, manifest)
            return

        if uninstall_all:
            plan = self._build_all_plan(state, manifest)
            if plan is None:
                return
        else:
            plan = self._build_components_plan(requested_components, state, manifest)

        self._print_plan(plan, dry_run=dry_run)

        if dry_run:
            info("Dry-run complete: no packages were removed, no files or state were modified.")
            return

        targets = list(plan.removable)
        if plan.shared and not uninstall_all:
            shared_names = ", ".join(real for _, real in plan.shared)
            warn(f"The following package(s) may be shared with other components or applications: {shared_names}")
            if confirm(
                f"Also include shared package(s) ({shared_names}) in removal? This may affect other applications.",
                default=False,
            ):
                targets.extend(plan.shared)

        if not targets:
            info("No eligible HelysIum-owned packages to remove. Personal configuration files were preserved.")
            return

        pkg_list = ", ".join(real for _, real in targets)
        if not confirm(
            f"Remove package(s) ({pkg_list})? Personal configuration files will NOT be deleted.",
            default=False,
        ):
            info("Uninstall cancelled.")
            return

        try:
            installer = PackageInstaller.get(
                getattr(self.args, "aur_helper", None) or state.aur_helper,
                getattr(self.args, "noconfirm", False),
            )
        except PackageError as exc:
            fatal(exc)
        removed, absent, skipped, failed = self._remove_packages(installer, targets)

        # Update recorded state only for packages that were actually removed or confirmed absent
        changed_state = False
        for manifest_name, _ in removed + absent:
            if manifest_name in state.packages:
                state.packages.pop(manifest_name, None)
                changed_state = True

        if not failed:
            for comp in plan.components:
                if comp in state.enabled_components:
                    state.enabled_components.remove(comp)
                    changed_state = True

        if changed_state:
            state.save()

        info(
            f"Uninstall summary: {len(removed)} removed, "
            f"{len(absent)} already absent, "
            f"{len(skipped)} skipped, "
            f"{len(failed)} failed."
        )
        info("Personal configuration files and user data were preserved.")
        if failed:
            warn(f"Failed to remove package(s): {', '.join(failed)}")
            raise SystemExit(1)

    def _print_usage_hint(self, state: DotsState, manifest: Manifest | None) -> None:
        info("No uninstall target specified. Personal configuration files are never deleted by this command.")
        if state.enabled_components:
            info(f"Recorded enabled components: {', '.join(state.enabled_components)}")
        elif manifest is not None and manifest.components:
            info(f"Available manifest components: {', '.join(manifest.components)}")
        info("Use '--component <name>' to uninstall a component, '--all' for full uninstall, or '--dry-run' to preview.")

    def _build_components_plan(
        self,
        requested_components: list[str],
        state: DotsState,
        manifest: Manifest | None,
    ) -> UninstallPlan:
        if manifest is None:
            fatal("local dotfiles manifest not found; cannot resolve component packages without network access.")

        unique_comps = list(dict.fromkeys(requested_components))
        unknown = [c for c in unique_comps if c not in manifest.components]
        if unknown:
            fatal(f"unknown component(s): {', '.join(unknown)}")

        # Packages referenced by top-level manifest or other enabled/default components
        other_refs: set[str] = set(manifest.packages)
        active_comps = set(state.enabled_components) | {
            name for name, comp in manifest.components.items() if comp.default
        }
        for other_name in active_comps:
            if other_name in unique_comps or other_name not in manifest.components:
                continue
            other_refs.update(manifest.components[other_name].packages)

        removable: list[tuple[str, str]] = []
        shared: list[tuple[str, str]] = []
        untracked: list[str] = []
        seen: set[str] = set()

        for comp_name in unique_comps:
            for pkg in manifest.components[comp_name].packages:
                if pkg.startswith("local:") or pkg in seen:
                    continue
                seen.add(pkg)

                if pkg not in state.packages:
                    untracked.append(pkg)
                    continue

                real_name = state.packages[pkg]
                if pkg in other_refs or pkg in SHARED_SYSTEM_PACKAGES or real_name in SHARED_SYSTEM_PACKAGES:
                    shared.append((pkg, real_name))
                else:
                    removable.append((pkg, real_name))

        return UninstallPlan(
            components=unique_comps,
            removable=removable,
            shared=shared,
            untracked=untracked,
        )

    def _build_all_plan(self, state: DotsState, manifest: Manifest | None) -> UninstallPlan | None:
        if state.applied_rev is None and not state.packages:
            warn(
                "No HelysIum installation state found; cannot reliably determine which packages belong to HelysIum. "
                "Refusing blind uninstall."
            )
            if manifest is not None and manifest.components:
                info(f"Manifest components available for inspection: {', '.join(manifest.components)}")
            info("Run 'helysium uninstall --component <name> --dry-run' to inspect a specific component.")
            return None

        removable: list[tuple[str, str]] = []
        shared: list[tuple[str, str]] = []
        for manifest_name, real_name in state.packages.items():
            if manifest_name in SHARED_SYSTEM_PACKAGES or real_name in SHARED_SYSTEM_PACKAGES:
                shared.append((manifest_name, real_name))
            else:
                removable.append((manifest_name, real_name))

        return UninstallPlan(
            components=list(state.enabled_components),
            removable=removable,
            shared=shared,
            untracked=[],
        )

    def _print_plan(self, plan: UninstallPlan, *, dry_run: bool) -> None:
        header = "Uninstall simulation (dry-run):" if dry_run else "Uninstall plan:"
        log(header)
        if plan.components:
            info(f"  Components: {', '.join(plan.components)}")
        if plan.removable:
            info(f"  Packages to remove: {', '.join(real for _, real in plan.removable)}")
        else:
            info("  Packages to remove: none")
        if plan.shared:
            warn(f"  Shared packages preserved: {', '.join(real for _, real in plan.shared)}")
        if plan.untracked:
            warn(
                f"  Untracked packages skipped (not recorded in HelysIum state): {', '.join(plan.untracked)}"
            )
        info("  Personal configuration files: preserved (never deleted)")

    def _remove_packages(
        self,
        installer: PackageInstaller,
        targets: list[tuple[str, str]],
    ) -> tuple[list[tuple[str, str]], list[tuple[str, str]], list[str], list[str]]:
        removed: list[tuple[str, str]] = []
        absent: list[tuple[str, str]] = []
        skipped: list[str] = []
        failed: list[str] = []

        for manifest_name, real_name in targets:
            if not installer.is_installed(real_name):
                info(f"Package already absent, skipping: {real_name}")
                absent.append((manifest_name, real_name))
                continue

            try:
                ok = installer.remove([real_name])
                if ok:
                    removed.append((manifest_name, real_name))
                else:
                    skipped.append(real_name)
            except PackageError as exc:
                warn(f"Failed to remove package '{real_name}': {exc}")
                failed.append(real_name)

        return removed, absent, skipped, failed
