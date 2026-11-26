import os
import re
import shutil
import subprocess
import tempfile
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from helysium.utils.io import confirm, fatal, info, warn

DEFAULT_AUR_HELPER = "paru"
AUR_HELPERS = DEFAULT_AUR_HELPER, "yay"
LOCAL_ONLY_PACKAGES = frozenset({"helysium-cli", "helysium-shell"})
# Arch Linux / libalpm dependency syntax: pkgname[(>=|<=|=|>|<)version]
_ARCH_DEP_NAME_RE = re.compile(r"^\s*([A-Za-z0-9@._+-]+)(?:\s*(?:>=|<=|=|>|<).*)?\s*$")


def parse_dep_pkgname(spec: str) -> str:
    """Extract the package name from an Arch dependency spec (e.g. 'helysium-shell>=0.2.0' -> 'helysium-shell')."""
    match = _ARCH_DEP_NAME_RE.match(spec)
    return match.group(1) if match else spec.strip()


class PackageError(Exception):
    """Raised when a package operation (install/remove/build/update) fails."""


class PackageInstallDeclined(Exception):
    """Raised when the user declines installing missing system packages."""

    def __init__(self, declined: list[str]) -> None:
        self.declined = list(declined)
        super().__init__(f"installation declined for packages: {', '.join(self.declined)}")


class DependencyStatus(Enum):
    ALREADY_INSTALLED = "already_installed"
    INSTALLED = "installed"
    DECLINED = "declined"
    FAILED = "failed"


@dataclass(frozen=True)
class DependencyResult:
    status: DependencyStatus
    already_installed: list[str]
    newly_installed: list[str]
    declined: list[str]
    missing_or_failed: list[str]

    @property
    def ok(self) -> bool:
        return self.status in (DependencyStatus.ALREADY_INSTALLED, DependencyStatus.INSTALLED)


@dataclass(frozen=True)
class PackageInstallSummary:
    installed: dict[str, str]
    required_installed: list[str]
    optional_installed: list[str]
    optional_skipped: list[str]
    optional_failed: list[str]


def _try_run(cmd: list[str], error_msg: str, **kwargs) -> None:
    """Run a subprocess, raising `PackageError` if it fails."""

    try:
        subprocess.run(cmd, check=True, **kwargs)
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        raise PackageError(error_msg) from e


def _read_srcinfo(directory: Path) -> dict[str, list[str]]:
    """Run `makepkg --printsrcinfo` in `directory`, grouping each key to its list of values."""

    try:
        srcinfo = subprocess.check_output(["makepkg", "--printsrcinfo"], cwd=directory, text=True)
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        raise PackageError(f"failed to read package metadata in {directory}") from e

    fields: dict[str, list[str]] = {}
    for line in srcinfo.splitlines():
        key, sep, value = line.partition("=")
        if not sep:
            continue
        fields.setdefault(key.strip(), []).append(value.strip())
    return fields


def _srcinfo_version(fields: dict[str, list[str]]) -> str | None:
    """Build the `[epoch:]pkgver-pkgrel` version string from parsed .SRCINFO fields, or None if absent."""

    pkgver = next(iter(fields.get("pkgver", [])), None)
    pkgrel = next(iter(fields.get("pkgrel", [])), None)
    if pkgver is None or pkgrel is None:
        return None

    version = f"{pkgver}-{pkgrel}"
    epoch = next(iter(fields.get("epoch", [])), None)
    return f"{epoch}:{version}" if epoch else version


def _vercmp(a: str, b: str) -> int:
    """Use pacman's `vercmp` to compare to package versions."""

    try:
        return int(subprocess.check_output(["vercmp", a, b], text=True).strip())
    except (subprocess.CalledProcessError, FileNotFoundError, ValueError) as e:
        warn(f"vercmp failed, assuming equal: {e}")
        return 0  # Don't rebuild when unable to check version


def _install_aur_helper(helper: str, noconfirm: bool = False) -> None:
    _ = noconfirm
    if not confirm(f"Install AUR helper '{helper}'? This requires root privileges.", default=False):
        raise PackageError(f"installation of AUR helper '{helper}' was not confirmed")

    pacman_cmd = ["sudo", "pacman", "-S", "--needed", "git", "base-devel"]
    _try_run(pacman_cmd, "failed to install AUR helper build dependencies")

    repo_url = f"https://aur.archlinux.org/{helper}.git"
    with tempfile.TemporaryDirectory() as repo_dir:
        _try_run(["git", "clone", repo_url, repo_dir], f"failed to clone {helper} from the AUR")

        makepkg_cmd = ["makepkg", "-si"]
        _try_run(makepkg_cmd, f"failed to build and install {helper}", cwd=repo_dir)

    try:
        if helper == "yay":
            subprocess.run(["yay", "-Y", "--gendb"], check=True)
            subprocess.run(["yay", "-Y", "--devel", "--save"], check=True)
        elif helper == "paru":
            subprocess.run(["paru", "--gendb"], check=True)
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        warn(f"failed to run AUR helper post install actions: {e}")


class PackageInstaller(ABC):
    @staticmethod
    def get(helper: str | None = None, noconfirm: bool = False) -> "PackageInstaller":
        """Pick a package installer: the requested/detected AUR helper on Arch, else a no-op."""

        # Not on Arch, can't install packages
        if shutil.which("pacman") is None:
            return NoopInstaller()

        # Explicitly given
        if helper:
            if not shutil.which(helper):
                if helper not in AUR_HELPERS:
                    fatal(f"given AUR helper {helper} is not installed and is unable to be installed automatically.")

                info(f"Given AUR helper not installed. Installing {helper}...")
                _install_aur_helper(helper, noconfirm)
            return ArchInstaller(helper, noconfirm)

        # Not given, find installed one
        for candidate in AUR_HELPERS:
            if shutil.which(candidate):
                return ArchInstaller(candidate, noconfirm)

        info(f"No AUR helper found. Installing {DEFAULT_AUR_HELPER}...")
        _install_aur_helper(DEFAULT_AUR_HELPER, noconfirm)
        return ArchInstaller(DEFAULT_AUR_HELPER, noconfirm)

    # --- Abstract methods ---

    @abstractmethod
    def install(self, packages: list[str]) -> list[str]:
        """Install `packages`, returning their real installed names (resolving provides, e.g. awk -> gawk)."""

    def install_with_optional(
        self,
        required: list[str],
        optional: list[str] | None = None,
        *,
        explicit: bool = True,
    ) -> PackageInstallSummary:
        """Install required packages (blocking on failure) and optional packages independently."""
        _ = explicit
        installed: dict[str, str] = {}
        req_installed: list[str] = []
        if required:
            real_req = self.install(required)
            installed.update(zip(required, real_req))
            req_installed = list(required)

        opt_installed: list[str] = []
        opt_skipped: list[str] = []
        opt_failed: list[str] = []
        seen_req = set(required)
        for pkg in dict.fromkeys(optional or []):
            if pkg in seen_req:
                continue
            try:
                real_opt = self.install([pkg])
                if real_opt:
                    installed[pkg] = real_opt[0]
                    opt_installed.append(pkg)
            except PackageInstallDeclined:
                warn(f"Optional package skipped (declined): {pkg}")
                opt_skipped.append(pkg)
            except PackageError as exc:
                warn(f"Optional package failed, continuing: {pkg} ({exc})")
                opt_failed.append(pkg)

        return PackageInstallSummary(
            installed=installed,
            required_installed=req_installed,
            optional_installed=opt_installed,
            optional_skipped=opt_skipped,
            optional_failed=opt_failed,
        )

    @abstractmethod
    def remove(self, packages: list[str]) -> bool:
        """Remove `packages`, returning True if removed (or already absent), False if declined."""

    @abstractmethod
    def build_install(self, directory: Path) -> list[str]:
        """Build and install the PKGBUILD in `directory`, returning the installed package names."""

    @abstractmethod
    def installed_version(self, package: str) -> str | None:
        """Return the installed version of `package`, or None if it is not installed."""

    def is_installed(self, package: str) -> bool:
        return self.installed_version(package) is not None

    @abstractmethod
    def needs_rebuild(self, directory: Path, packages: list[str]) -> bool:
        """Whether the PKGBUILD in `directory` would build a version differing from the installed `packages`."""

    @abstractmethod
    def system_update(self) -> None: ...


class NoopInstaller(PackageInstaller):
    """Used off Arch, where the dots' packages are not available via pacman/AUR."""

    def install(self, packages: list[str]) -> list[str]:
        if packages:
            info(f"Skipping package install (not on Arch): {', '.join(packages)}")
        return packages

    def remove(self, packages: list[str]) -> bool:
        if packages:
            info(f"Skipping package removal (not on Arch): {', '.join(packages)}")
        return True

    def build_install(self, directory: Path) -> list[str]:
        info(f"Skipping local package build (not on Arch): {directory}")
        return []

    def installed_version(self, package: str) -> str | None:
        return None

    def needs_rebuild(self, directory: Path, packages: list[str]) -> bool:
        return False

    def system_update(self) -> None:
        info("Skipping system update (not on Arch)")


class ArchInstaller(PackageInstaller):
    def __init__(self, helper: str, noconfirm: bool = False) -> None:
        self.helper = helper
        self.noconfirm = noconfirm
        self.flags: list[str] = []

    def install(self, packages: list[str], explicit: bool = True) -> list[str]:
        if not packages:
            return []

        unique_packages = list(dict.fromkeys(packages))
        missing = self.missing_dependencies(unique_packages)

        missing_local = [pkg for pkg in missing if parse_dep_pkgname(pkg) in LOCAL_ONLY_PACKAGES]
        if missing_local:
            raise PackageError(
                f"local HelysIum package(s) not installed: {', '.join(missing_local)}. "
                "Build and install them from their local PKGBUILD first (see BOOTSTRAP.md); "
                "they are not fetched from the AUR."
            )

        if missing:
            if not confirm(
                f"Install system packages ({', '.join(missing)}) using {self.helper}? This requires root privileges.",
                default=False,
            ):
                info("Skipping package installation.")
                raise PackageInstallDeclined(missing)

            cmd = [self.helper, "-S", "--needed", *self.flags]
            if not explicit:
                cmd.append("--asdeps")  # Set install reason to dep (does not affect already installed packages)
            _try_run(cmd + missing, f"failed to install packages: {', '.join(missing)}")

        # Resolve virtual/`provides` names (e.g. awk -> gawk) and verify presence
        resolved_map: dict[str, str] = {}
        still_missing: list[str] = []
        for pkg in unique_packages:
            q = self.query(pkg)
            if q is None:
                still_missing.append(pkg)
            else:
                resolved_map[pkg] = q[0]

        if still_missing:
            raise PackageError(f"packages still missing after installation: {', '.join(still_missing)}")

        # Force install reason to explicit install only for newly installed packages
        # (`-D` only accepts real installed names and requires root privileges)
        if explicit and missing:
            newly_installed_real = list(dict.fromkeys(resolved_map[pkg] for pkg in missing))
            try:
                subprocess.run([self.helper, "-D", "--asexplicit", *self.flags, *newly_installed_real], check=True)
            except (subprocess.CalledProcessError, FileNotFoundError):
                warn(f"failed to mark packages as explicitly installed: {', '.join(newly_installed_real)}")

        # Return real names matching input order to be stored in dots state
        return [resolved_map[pkg] for pkg in packages]

    def install_with_optional(
        self,
        required: list[str],
        optional: list[str] | None = None,
        *,
        explicit: bool = True,
    ) -> PackageInstallSummary:
        """Install required packages (blocking) then optional packages one by one without aborting on optional failure."""
        installed: dict[str, str] = {}
        req_installed: list[str] = []
        if required:
            real_req = self.install(required, explicit=explicit)
            installed.update(zip(required, real_req))
            req_installed = list(dict.fromkeys(required))

        opt_installed: list[str] = []
        opt_skipped: list[str] = []
        opt_failed: list[str] = []

        seen_req = set(required)
        unique_optional = [pkg for pkg in dict.fromkeys(optional or []) if pkg not in seen_req]
        for pkg in unique_optional:
            try:
                missing = self.missing_dependencies([pkg])
            except PackageError as exc:
                warn(f"Optional package check failed, skipping {pkg}: {exc}")
                opt_failed.append(pkg)
                continue

            if not missing:
                q = self.query(pkg)
                installed[pkg] = q[0] if q is not None else pkg
                opt_skipped.append(pkg)
                continue

            try:
                real_opt = self.install([pkg], explicit=explicit)
                installed[pkg] = real_opt[0]
                opt_installed.append(pkg)
            except PackageInstallDeclined:
                warn(f"Optional package skipped (declined): {pkg}")
                opt_skipped.append(pkg)
            except PackageError as exc:
                warn(f"Optional package failed, continuing: {pkg} ({exc})")
                opt_failed.append(pkg)

        if unique_optional:
            info(
                f"Package summary: {len(req_installed)} required, "
                f"{len(opt_installed)} optional installed, "
                f"{len(opt_skipped)} optional skipped, "
                f"{len(opt_failed)} optional failed."
            )
            if opt_failed:
                warn(f"Failed optional package(s): {', '.join(opt_failed)}")

        return PackageInstallSummary(
            installed=installed,
            required_installed=req_installed,
            optional_installed=opt_installed,
            optional_skipped=opt_skipped,
            optional_failed=opt_failed,
        )

    def missing_dependencies(self, depends: list[str]) -> list[str]:
        """Return the subset of dependency specs not currently satisfied according to `pacman -T`."""
        unique_deps = list(dict.fromkeys(depends))
        if not unique_deps:
            return []

        try:
            result = subprocess.run(
                ["pacman", "-T", *unique_deps],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
        except FileNotFoundError as e:
            raise PackageError("pacman not found while checking dependencies") from e

        if result.returncode == 0:
            return []
        if result.returncode == 127:
            return [line.strip() for line in result.stdout.splitlines() if line.strip()]

        err_detail = result.stderr.strip() or f"exit code {result.returncode}"
        raise PackageError(f"pacman -T failed while checking dependencies: {err_detail}")

    def resolve_dependencies(self, depends: list[str]) -> DependencyResult:
        """Check and install dependencies using `pacman -T`, distinguishing all 4 states."""
        unique_deps = list(dict.fromkeys(depends))
        if not unique_deps:
            return DependencyResult(
                status=DependencyStatus.ALREADY_INSTALLED,
                already_installed=[],
                newly_installed=[],
                declined=[],
                missing_or_failed=[],
            )

        missing_before = self.missing_dependencies(unique_deps)
        missing_set = set(missing_before)
        already_installed = [dep for dep in unique_deps if dep not in missing_set]

        if not missing_before:
            return DependencyResult(
                status=DependencyStatus.ALREADY_INSTALLED,
                already_installed=already_installed,
                newly_installed=[],
                declined=[],
                missing_or_failed=[],
            )

        if not confirm(
            f"Install missing dependencies ({', '.join(missing_before)}) using {self.helper}? This requires root privileges.",
            default=False,
        ):
            info("Skipping dependency installation.")
            return DependencyResult(
                status=DependencyStatus.DECLINED,
                already_installed=already_installed,
                newly_installed=[],
                declined=missing_before,
                missing_or_failed=[],
            )

        cmd = [self.helper, "-S", "--needed", "--asdeps", *self.flags, *missing_before]
        cmd_failed = False
        try:
            subprocess.run(cmd, check=True)
        except (subprocess.CalledProcessError, FileNotFoundError):
            cmd_failed = True

        still_missing = self.missing_dependencies(missing_before)
        still_missing_set = set(still_missing)
        newly_installed = [dep for dep in missing_before if dep not in still_missing_set]

        if cmd_failed or still_missing:
            return DependencyResult(
                status=DependencyStatus.FAILED,
                already_installed=already_installed,
                newly_installed=newly_installed,
                declined=[],
                missing_or_failed=still_missing or missing_before,
            )

        return DependencyResult(
            status=DependencyStatus.INSTALLED,
            already_installed=already_installed,
            newly_installed=newly_installed,
            declined=[],
            missing_or_failed=[],
        )

    def remove(self, packages: list[str]) -> bool:
        if not packages:
            return True

        # Skip packages that aren't installed
        installed = [pkg for pkg in packages if self.is_installed(pkg)]
        if skipped := [pkg for pkg in packages if pkg not in installed]:
            info(f"Already removed, skipping: {', '.join(skipped)}")
        if not installed:
            return True

        if not confirm(
            f"Remove system packages ({', '.join(installed)}) using {self.helper}? This requires root privileges.",
            default=False,
        ):
            info("Skipping package removal.")
            return False

        _try_run([self.helper, "-Rns", *self.flags, *installed], f"failed to remove packages: {', '.join(installed)}")
        return True

    def build_install(self, directory: Path) -> list[str]:
        fields = _read_srcinfo(directory)
        names = fields.get("pkgname", [])
        depends = list(dict.fromkeys([*fields.get("depends", []), *fields.get("makedepends", [])]))

        pkg_label = ", ".join(names) if names else directory.name
        if not confirm(
            f"Build and install local package ({pkg_label}) from {directory}? This requires root privileges.",
            default=False,
        ):
            info(f"Skipping local package build in {directory}.")
            return []

        if depends:
            dep_result = self.resolve_dependencies(depends)
            if dep_result.status == DependencyStatus.DECLINED:
                info(
                    f"Skipping local package build in {directory} "
                    f"(declined dependencies: {', '.join(dep_result.declined)})."
                )
                return []
            if not dep_result.ok:
                raise PackageError(
                    f"failed to satisfy dependencies for {directory}: {', '.join(dep_result.missing_or_failed)}"
                )

        # Stop makepkg from resetting sudo
        env = {**os.environ, "PACMAN_AUTH": "sudo"}
        # -f = force, -s = sync deps, -i = install
        _try_run(
            ["makepkg", "-fsi", *self.flags], f"failed to build local package in {directory}", cwd=directory, env=env
        )

        # Clean build artifacts
        for artifact in directory.glob("*.pkg.tar*"):
            try:
                artifact.unlink()
            except OSError as e:
                warn(f"failed to remove build artifact {artifact}: {e}")

        return names

    def query(self, package: str) -> tuple[str, str] | None:
        """Return the installed (name, version) of `package`, resolving `provides` (e.g. awk -> gawk), or None."""

        result = subprocess.run(
            ["pacman", "-Q", package],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        if result.returncode != 0:
            return None

        # `pacman -Q` resolves provides and prints "<real name> <version>"
        parts = result.stdout.split()
        return (parts[0], parts[1]) if len(parts) >= 2 else None

    def _installed_name(self, package: str) -> str:
        """Resolve `package` to its real installed name (handles provides), falling back to the given name."""

        query = self.query(package)
        return query[0] if query else package

    def installed_version(self, package: str) -> str | None:
        query = self.query(package)
        return query[1] if query and query[0] == package else None  # Name is checked exactly

    def needs_rebuild(self, directory: Path, packages: list[str]) -> bool:
        built = _srcinfo_version(_read_srcinfo(directory))
        if built is None:
            return False  # Can't determine the source version, leave as is

        # Rebuild when installed version < repo version
        # Don't rebuild packages that have been removed
        return any(
            (installed := self.installed_version(pkg)) is not None and _vercmp(built, installed) > 0 for pkg in packages
        )

    def system_update(self) -> None:
        if not confirm(
            f"Perform system update ({self.helper} -Syu)? This requires root privileges.",
            default=False,
        ):
            info("Skipping system update.")
            return
        _try_run([self.helper, "-Syu", *self.flags], "failed to perform system update")
