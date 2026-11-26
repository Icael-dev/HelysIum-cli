import shutil
import tempfile
import textwrap
from argparse import Namespace
from pathlib import Path

from helysium.utils.dots.deployer import BackupError, Deployer
from helysium.utils.dots.manifest import ComponentError, Manifest, ManifestError
from helysium.utils.dots.misc import build_local_packages, run_hooks
from helysium.utils.dots.packages import (
    DEFAULT_AUR_HELPER,
    NoopInstaller,
    PackageError,
    PackageInstallDeclined,
    PackageInstaller,
)
from helysium.utils.dots.source import DotsSource, SourceError
from helysium.utils.dots.state import DotsState
from helysium.utils.io import confirm, disable_input, fatal, info, log, pause, prompt_selection, warn
from helysium.utils.paths import (
    c_state_dir,
    config_backup_dir,
    config_dir,
)


def _parse_list_arg(value: str | None) -> list[str] | None:
    if value is None:
        return None
    return [item.strip() for item in value.split(",") if item.strip()]


class Command:
    args: Namespace

    def __init__(self, args: Namespace) -> None:
        self.args = args

    def run(self) -> None:
        if self.args.noconfirm:
            disable_input()

        self.print_greeting()
        self.create_backup()

        source, tip, manifest = self.fetch_manifest()
        no_hooks = bool(getattr(self.args, "no_hooks", False))
        if getattr(self.args, "no_packages", False):
            installer: PackageInstaller = NoopInstaller()
            packages: dict[str, str] = {}
            local_packages: dict[str, list[str]] = {}
        else:
            try:
                installer, packages, local_packages = self.install_packages(source, manifest)
            except PackageInstallDeclined as e:
                info(
                    f"Installation aborted: required packages were not installed ({', '.join(e.declined)}). "
                    "Re-run with --no-packages to deploy dotfiles only."
                )
                raise SystemExit(1)
            except PackageError as e:
                fatal(e)
            if not no_hooks:
                run_hooks(manifest, "post_package")

        # Save intermediate state before config deployment (applied_rev=None so incomplete
        # installs are never reported as finished to `helysium update` or `helysium -v`).
        aur_helper = getattr(installer, "helper", DEFAULT_AUR_HELPER)
        DotsState(
            aur_helper=aur_helper,
            applied_rev=None,
            enabled_components=manifest.enabled_components,
            packages=packages,
            local_packages=local_packages,
            deployed_files={},
        ).save()

        deployed: dict[str, str] = {}
        try:
            deployed = self.deploy_configs(source, manifest, deployed_out=deployed)
        except BaseException:
            # Persist actually deployed files so far while keeping applied_rev=None
            DotsState(
                aur_helper=aur_helper,
                applied_rev=None,
                enabled_components=manifest.enabled_components,
                packages=packages,
                local_packages=local_packages,
                deployed_files=deployed,
            ).save()
            raise

        if not no_hooks:
            run_hooks(manifest, "post_install")

        DotsState(
            aur_helper=aur_helper,
            applied_rev=tip,
            enabled_components=manifest.enabled_components,
            packages=packages,
            local_packages=local_packages,
            deployed_files=deployed,
        ).save()

        self.print_done()

    def print_greeting(self) -> None:
        print(
            "\033[38;2;150;241;241m"  # HelysIum colour
            + textwrap.dedent(
                r"""
                ╭──────────────────────────────────────────────────────╮
                │   _   _      _           ___                         │
                │  | | | | ___| |_   _ ___|_ _|_   _ _ __ ___          │
                │  | |_| |/ _ \ | | | / __|| || | | | '_ ` _ \         │
                │  |  _  |  __/ | |_| \__ \| || |_| | | | | | |        │
                │  |_| |_|\___|_|\__, |___/___|\__,_|_| |_| |_|        │
                │                |___/                                 │
                ╰──────────────────────────────────────────────────────╯
                """
            )
            + "\033[0m"
        )
        info("Welcome to the HelysIum dotfiles installer!")
        info("Here's a quick overview on what this command is going to do:")
        info("  - Install dependencies")
        info("  - Install config files")
        info("The installer does NOT set up hardware/system level configs (e.g. drivers). Please do this yourself.")
        pause()
        print()

    def create_backup(self) -> None:
        if not config_dir.exists():
            return

        if not confirm("Back up the config directory?", default=True):
            return

        has_existing = config_backup_dir.exists() or config_backup_dir.is_symlink()
        if has_existing:
            if not confirm("A backup already exists, overwrite?", default=False):
                info("Not creating backup.")
                return

        log(f"Creating a backup of {config_dir}...")
        parent = config_backup_dir.parent
        parent.mkdir(parents=True, exist_ok=True)
        staging_dir = Path(tempfile.mkdtemp(prefix=f".{config_backup_dir.name}.tmp-", dir=parent))
        old_dir: Path | None = None

        try:
            shutil.copytree(config_dir, staging_dir, symlinks=True, dirs_exist_ok=True)
            shutil.copystat(config_dir, staging_dir)

            if has_existing:
                old_dir = Path(tempfile.mkdtemp(prefix=f".{config_backup_dir.name}.old-", dir=parent))
                old_dir.rmdir()
                config_backup_dir.rename(old_dir)
                try:
                    staging_dir.rename(config_backup_dir)
                except BaseException:
                    # Roll back previous backup if promoting staging_dir fails
                    if old_dir.exists() and not config_backup_dir.exists():
                        old_dir.rename(config_backup_dir)
                    raise
            else:
                staging_dir.rename(config_backup_dir)
        except BaseException:
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)
            raise
        else:
            if old_dir is not None and old_dir.exists():
                shutil.rmtree(old_dir, ignore_errors=True)

        info(f"Created backup at {config_backup_dir}")

    def fetch_manifest(self) -> tuple[DotsSource, str, Manifest]:
        print()
        log("Fetching dots repo...")
        source = DotsSource()
        try:
            source.ensure()
            tip = source.checkout_tip()
        except SourceError as e:
            fatal(e)

        enable = _parse_list_arg(self.args.enable_components)
        disable = _parse_list_arg(self.args.disable_components)
        try:
            manifest = source.manifest_at(tip)

            # No flags given, prompt user for non-default components
            if enable is None and disable is None:
                optional = [name for name, comp in manifest.components.items() if not comp.default]
                if optional:
                    enable = prompt_selection(optional, "Components to enable?")

            manifest.resolve_components(enable=enable, disable=disable)
        except (SourceError, ManifestError, ComponentError) as e:
            fatal(e)

        names = ", ".join(manifest.enabled_components) or "none"
        info(f"Enabled components: {names}")

        return source, tip, manifest

    def _is_home_zshenv(self, dest: Path) -> bool:
        home_zshenv = Path.home() / ".zshenv"
        return dest == home_zshenv or dest.expanduser().resolve(strict=False) == home_zshenv.resolve(strict=False)

    def _zshenv_backup_path(self) -> Path:
        return c_state_dir / "backups" / "zshenv.bak"

    def backup_zshenv(self, dest: Path, deployer: Deployer) -> Path | None:
        """Back up an existing ~/.zshenv before overwriting it.

        Returns the backup path if a backup was created, or None if ~/.zshenv did
        not exist. Raises BackupError if the backup failed or overwrite was declined.
        """
        backup_target = self._zshenv_backup_path()
        saved = deployer.backup_file(
            dest,
            backup_target,
            confirm_overwrite=lambda p: confirm(
                f"A backup of {dest} already exists at {p}, overwrite?", default=False
            ),
        )
        if saved is not None:
            info(f"Created backup of {dest} at {saved}")
        return saved

    def deploy_configs(
        self,
        source: DotsSource,
        manifest: Manifest,
        deployed_out: dict[str, str] | None = None,
    ) -> dict[str, str]:
        print()
        log("Installing configs...")
        deployer = Deployer()
        if deployed_out is not None:
            deployer.deployed_files = deployed_out
        for entry in manifest.enabled_entries():
            src = source.working_path(entry.expanded_src())
            if not src.exists():
                warn(f"missing in source, skipping: {entry.src}")
                continue

            dests = entry.expanded_dests()
            if not dests:
                warn(f"dest glob matched nothing, skipping: {entry.dest}")
                continue

            for dest in dests:
                dest_path = Path(dest)
                if self._is_home_zshenv(dest_path):
                    try:
                        self.backup_zshenv(dest_path, deployer)
                    except BackupError as e:
                        warn(f"skipping deployment of {dest_path}: {e}")
                        continue
                deployer.place(src, dest_path)
                info(f"{entry.src} -> {dest_path}")

        return deployer.deployed_files

    def install_packages(
        self, source: DotsSource, manifest: Manifest
    ) -> tuple[PackageInstaller, dict[str, str], dict[str, list[str]]]:
        installer = PackageInstaller.get(self.args.aur_helper, self.args.noconfirm)

        packages: dict[str, str] = {}
        desired = manifest.enabled_packages()
        if desired:
            print()
            log("Installing packages...")
            optional_pkgs = (
                manifest.enabled_optional_packages() if hasattr(manifest, "enabled_optional_packages") else []
            )
            if optional_pkgs and hasattr(manifest, "enabled_required_packages"):
                required_pkgs = manifest.enabled_required_packages()
                summary = installer.install_with_optional(required_pkgs, optional_pkgs)
                packages = summary.installed
            else:
                # Record each desired name -> its real installed name so removal later is exact
                packages = dict(zip(desired, installer.install(desired)))

        local_packages = {}
        local_dirs = manifest.enabled_local_packages()
        if local_dirs:
            print()
            log("Building local packages...")
            local_packages = build_local_packages(installer, source, local_dirs)

        return installer, packages, local_packages

    def print_done(self) -> None:
        print()
        info("All done! HelysIum has been installed.")
        info("A few things to finish up:")
        info("  - A reboot is recommended for all changes to take effect")
        info("  - Edit `~/.config/helysium/hypr-vars.lua` to set default apps, keybinds and much more")
        info("  - Edit `~/.config/helysium/hypr-user.lua` to set your monitor layout and other Hyprland configs")
        info("  - Run `helysium update` later to pull in the latest changes")
        info("Enjoy! For support or bug reports, visit https://github.com/Icael-dev/HelysIum-cli/issues")
