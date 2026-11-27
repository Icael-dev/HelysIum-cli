#!/usr/bin/env bash
set -euo pipefail

# HelysIum-cli automated Arch Linux installer from a GitHub clone.
# Uses packaging/arch/PKGBUILD as the single source of truth and delegates
# official + AUR dependency resolution to yay or paru (`<helper> -Bi .`).

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
PKGBUILD_DIR="${SCRIPT_DIR}/packaging/arch"
OS_RELEASE_FILE="${HELYSIUM_OS_RELEASE:-/etc/os-release}"
AUR_BASE_URL="${HELYSIUM_AUR_BASE_URL:-https://aur.archlinux.org}"

TMP_DIR=""
TMP_SRCINFO=""
CREATED_SRCINFO=""
CHILD_PID=""

cleanup() {
    if [[ -n "$CHILD_PID" ]] && kill -0 "$CHILD_PID" 2>/dev/null; then
        kill "$CHILD_PID" 2>/dev/null || true
        wait "$CHILD_PID" 2>/dev/null || true
    fi
    if [[ -n "$CREATED_SRCINFO" && -f "$CREATED_SRCINFO" ]]; then
        rm -f -- "$CREATED_SRCINFO"
    fi
    if [[ -n "$TMP_SRCINFO" && -f "$TMP_SRCINFO" ]]; then
        rm -f -- "$TMP_SRCINFO"
    fi
    if [[ -n "$TMP_DIR" && -d "$TMP_DIR" ]]; then
        rm -rf -- "$TMP_DIR"
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

info() {
    printf ':: %s\n' "$*"
}

warn() {
    printf ':: Warning: %s\n' "$*" >&2
}

err() {
    printf ':: Error: %s\n' "$*" >&2
}

confirm_prompt() {
    local prompt="$1"
    local reply=""
    printf ':: %s [y/N] ' "$prompt"
    if ! IFS= read -r reply; then
        printf '\n'
        return 1
    fi
    case "${reply,,}" in
        y|yes) return 0 ;;
        *) return 1 ;;
    esac
}

# --- Step A: Initial checks ---

if [[ "${EUID:-$(id -u)}" -eq 0 || "${HELYSIUM_TEST_EUID:-}" == "0" ]]; then
    err "Do not run install.sh as root (makepkg refuses root execution). Run as a regular user."
    exit 1
fi

if [[ ! -f "${PKGBUILD_DIR}/PKGBUILD" ]]; then
    err "PKGBUILD not found at ${PKGBUILD_DIR}/PKGBUILD. Run install.sh from the HelysIum-cli repository."
    exit 1
fi

is_arch_compatible() {
    if [[ -r "$OS_RELEASE_FILE" ]]; then
        local id_val="" id_like_val=""
        id_val="$(grep -E '^ID=' "$OS_RELEASE_FILE" | head -n 1 | cut -d= -f2- | tr -d '"' | tr -d "'" || true)"
        id_like_val="$(grep -E '^ID_LIKE=' "$OS_RELEASE_FILE" | head -n 1 | cut -d= -f2- | tr -d '"' | tr -d "'" || true)"
        if [[ "$id_val" == "arch" || "$id_like_val" == *arch* ]]; then
            return 0
        fi
    fi
    command -v pacman >/dev/null 2>&1
}

if ! is_arch_compatible; then
    err "Unsupported operating system: Arch Linux (or an Arch-based distribution with pacman) is required."
    exit 1
fi

if ! command -v pacman >/dev/null 2>&1; then
    err "Required tool 'pacman' not found in PATH."
    exit 1
fi

if ! command -v sudo >/dev/null 2>&1; then
    err "Required tool 'sudo' not found in PATH. Install and configure sudo first."
    exit 1
fi

missing_prereqs=()
if ! command -v git >/dev/null 2>&1; then
    missing_prereqs+=("git")
fi
if ! command -v makepkg >/dev/null 2>&1 || ! pacman -Qq base-devel >/dev/null 2>&1; then
    missing_prereqs+=("base-devel")
fi

if (( ${#missing_prereqs[@]} > 0 )); then
    warn "Missing official prerequisites: ${missing_prereqs[*]}"
    if ! confirm_prompt "Install missing prerequisites (${missing_prereqs[*]}) via 'sudo pacman -S --needed'?"; then
        info "Installation cancelled."
        exit 1
    fi
    info "Installing prerequisites: ${missing_prereqs[*]}"
    if ! sudo pacman -S --needed "${missing_prereqs[@]}"; then
        err "Failed to install prerequisites (${missing_prereqs[*]}) via pacman."
        exit 1
    fi
fi

# --- Step B: AUR helper detection & selection ---

HAS_YAY=0
HAS_PARU=0
command -v yay >/dev/null 2>&1 && HAS_YAY=1
command -v paru >/dev/null 2>&1 && HAS_PARU=1

AUR_HELPER=""
NEED_BOOTSTRAP=0

if (( HAS_YAY == 1 && HAS_PARU == 0 )); then
    AUR_HELPER="yay"
    info "Detected AUR helper: yay"
elif (( HAS_PARU == 1 && HAS_YAY == 0 )); then
    AUR_HELPER="paru"
    info "Detected AUR helper: paru"
elif (( HAS_YAY == 1 && HAS_PARU == 1 )); then
    info "Both 'yay' and 'paru' are installed."
    printf ':: Select AUR helper to use [1=yay (default), 2=paru, q=cancel]: '
    choice=""
    if ! IFS= read -r choice; then
        printf '\n'
        info "Installation cancelled."
        exit 1
    fi
    case "${choice,,}" in
        ""|1|yay) AUR_HELPER="yay" ;;
        2|paru) AUR_HELPER="paru" ;;
        q|quit|cancel|n|no)
            info "Installation cancelled."
            exit 0
            ;;
        *)
            err "Invalid selection '${choice}'. Expected 1 (yay), 2 (paru), or q (cancel)."
            exit 1
            ;;
    esac
    info "Selected AUR helper: ${AUR_HELPER}"
else
    warn "No AUR helper (yay or paru) is currently installed."
    printf ':: Choose an AUR helper to install from the official AUR [1=yay, 2=paru, q=cancel]: '
    choice=""
    if ! IFS= read -r choice; then
        printf '\n'
        info "Installation cancelled."
        exit 1
    fi
    case "${choice,,}" in
        1|yay)
            AUR_HELPER="yay"
            NEED_BOOTSTRAP=1
            ;;
        2|paru)
            AUR_HELPER="paru"
            NEED_BOOTSTRAP=1
            ;;
        ""|q|quit|cancel|n|no)
            info "Installation cancelled."
            exit 0
            ;;
        *)
            err "Invalid selection '${choice}'. Expected 1 (yay), 2 (paru), or q (cancel)."
            exit 1
            ;;
    esac
fi

# --- Step C: Bootstrap chosen AUR helper ---

if (( NEED_BOOTSTRAP == 1 )); then
    helper_url="${AUR_BASE_URL}/${AUR_HELPER}.git"
    if ! confirm_prompt "Clone and install '${AUR_HELPER}' from ${helper_url} using 'makepkg -si' (requires sudo)?"; then
        info "Installation cancelled."
        exit 0
    fi

    TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/helysium-aur-helper.XXXXXX")"
    info "Cloning ${AUR_HELPER} from ${helper_url}..."
    if ! git clone --depth=1 "$helper_url" "${TMP_DIR}/${AUR_HELPER}"; then
        err "Failed to clone AUR helper '${AUR_HELPER}' from ${helper_url}."
        exit 1
    fi

    info "Building and installing ${AUR_HELPER} with makepkg -si..."
    if ! (cd "${TMP_DIR}/${AUR_HELPER}" && makepkg -si); then
        err "Failed to build or install AUR helper '${AUR_HELPER}'."
        exit 1
    fi

    if ! command -v "$AUR_HELPER" >/dev/null 2>&1; then
        err "AUR helper '${AUR_HELPER}' was built, but is still not found in PATH."
        exit 1
    fi
    info "AUR helper '${AUR_HELPER}' is ready."
fi

# --- Step D: Generate/validate .SRCINFO and build/install local PKGBUILD ---

SRCINFO_PATH="${PKGBUILD_DIR}/.SRCINFO"
TMP_SRCINFO="$(mktemp "${TMPDIR:-/tmp}/helysium-srcinfo.XXXXXX")"

info "Generating package metadata (.SRCINFO) from PKGBUILD..."
if ! (cd "$PKGBUILD_DIR" && makepkg --printsrcinfo) > "$TMP_SRCINFO"; then
    err "Failed to generate .SRCINFO via 'makepkg --printsrcinfo' in ${PKGBUILD_DIR}."
    exit 1
fi

if [[ ! -s "$TMP_SRCINFO" ]] || ! grep -Eq '^[[:space:]]*pkgbase[[:space:]]*=' "$TMP_SRCINFO" || ! grep -Eq '^[[:space:]]*pkgname[[:space:]]*=' "$TMP_SRCINFO"; then
    err "Generated .SRCINFO is empty or invalid (missing pkgbase/pkgname metadata)."
    exit 1
fi

if [[ -e "$SRCINFO_PATH" || -L "$SRCINFO_PATH" ]]; then
    if cmp -s "$TMP_SRCINFO" "$SRCINFO_PATH"; then
        info "Existing .SRCINFO matches PKGBUILD; reusing it without modification."
    else
        err "Existing ${SRCINFO_PATH} differs from 'makepkg --printsrcinfo' output."
        err "Refusing to overwrite it automatically; please review or update ${SRCINFO_PATH} manually."
        exit 1
    fi
else
    cp -- "$TMP_SRCINFO" "$SRCINFO_PATH"
    CREATED_SRCINFO="$SRCINFO_PATH"
    info "Created temporary .SRCINFO for local AUR build (will be cleaned up automatically)."
fi

info "Building and installing HelysIum-cli from ${PKGBUILD_DIR} using '${AUR_HELPER} -Bi .'..."
rc=0
(cd "$PKGBUILD_DIR" && exec "$AUR_HELPER" -Bi .) &
CHILD_PID=$!
wait "$CHILD_PID" || rc=$?
CHILD_PID=""

# --- Step E: Result ---

if (( rc != 0 )); then
    err "Failed to build or install HelysIum-cli with '${AUR_HELPER} -Bi .' (exit code ${rc})."
    err "If an official or AUR dependency (such as 'python-materialyoucolor') failed to resolve, inspect the output above and retry."
    exit "$rc"
fi

info "HelysIum-cli has been built and installed successfully using ${AUR_HELPER}."
info "Run 'helysium --version' or 'helysium doctor' to verify your installation."
