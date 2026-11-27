# helysium-cli

The main control script for the HelysIum dotfiles.

<details><summary id="dependencies">External dependencies</summary>

- [`libnotify`](https://gitlab.gnome.org/GNOME/libnotify) - sending notifications
- [`swappy`](https://github.com/jtheoof/swappy) - screenshot editor
- [`grim`](https://gitlab.freedesktop.org/emersion/grim) - taking screenshots
- [`dart-sass`](https://github.com/sass/dart-sass) - discord theming (optional)
- [`wl-clipboard`](https://github.com/bugaevc/wl-clipboard) - copying to clipboard
- [`slurp`](https://github.com/emersion/slurp) - selecting an area
- [`gpu-screen-recorder`](https://git.dec05eba.com/gpu-screen-recorder/about) - screen recording
- `glib2` - closing notifications (`gdbus`)
- `dconf` - GTK/GNOME theme settings integration
- `psmisc` - live theme reload (`killall`) for `btop`, `htop`, and `cava`
- [`cliphist`](https://github.com/sentriz/cliphist) - clipboard history
- [`fuzzel`](https://codeberg.org/dnkl/fuzzel) - clipboard history/emoji picker
- [`ffmpeg`](https://ffmpeg.org) - video wallpaper detection and colour generation
- `python-pillow` and `python-materialyoucolor` - required Python runtime dependencies

</details>

## Installation

> [!NOTE]
> `helysium-cli` does **not** automatically install or bootstrap an AUR helper (`yay` or `paru`).
> Choose and install your preferred AUR helper yourself if you want helper-assisted AUR installs.

### Arch Linux (from AUR)

Once published on the AUR, if you already have an AUR helper installed:

```sh
yay -S helysium-cli
```

Or with `paru`:

```sh
paru -S helysium-cli
```

Your AUR helper will resolve both official dependencies (`python-pillow`, build tools) and the required AUR runtime dependency (`python-materialyoucolor`).

### Arch Linux (from GitHub — recommended automated script)

Clone the repository and run `./install.sh`:

```sh
git clone https://github.com/Icael-dev/HelysIum-cli.git
cd HelysIum-cli
./install.sh
```

What `./install.sh` does:
1. Checks Arch Linux compatibility, non-root execution, and official prerequisites (`git`, `base-devel`, `pacman`, `sudo`), asking for confirmation before installing missing prerequisites via `pacman`.
2. Detects `yay` or `paru`. If both are installed, it asks which one to use. If neither is installed, it asks you to choose `yay` or `paru` and requests explicit confirmation before cloning and building it from the official AUR with `makepkg -si`.
3. Reads `packaging/arch/PKGBUILD` metadata via `makepkg --printsrcinfo`, installs missing official and AUR dependencies (`python-pillow`, `python-materialyoucolor`, Python build tools) via `yay` or `paru`, and then builds and installs `helysium-cli` locally with `makepkg -Cfsi` (forcing a clean rebuild from the current checkout).

> [!NOTE]
> `makepkg -si` alone **cannot** resolve AUR dependencies such as `python-materialyoucolor`.
> If you prefer not to use `./install.sh`, follow the manual procedure below.

### Arch Linux (from GitHub — manual `makepkg -si`)

1. Install build prerequisites (`base-devel`, Python packaging tools) and official runtime dependencies via `pacman`:

```sh
sudo pacman -S --needed base-devel git python-build python-installer python-hatchling python-wheel python-pillow
```

2. Install the required AUR dependency `python-materialyoucolor` (since `makepkg -si` alone does not resolve AUR dependencies):

- If you have `yay` or `paru`:

```sh
yay -S python-materialyoucolor
# or: paru -S python-materialyoucolor
```

- If you do **not** have an AUR helper installed, build and install it manually with `makepkg`:

```sh
git clone https://aur.archlinux.org/python-materialyoucolor.git
cd python-materialyoucolor
makepkg -si
cd ..
```

3. Clone `HelysIum-cli` from GitHub, build the package, and install it with `makepkg`:

```sh
git clone https://github.com/Icael-dev/HelysIum-cli.git
cd HelysIum-cli/packaging/arch
makepkg -si
```

**Limits and troubleshooting:**
- Never run `./install.sh` or `makepkg` as `root`.
- Building `yay` or `paru` from AUR requires network access and `sudo` privileges for `pacman`.
- If an AUR dependency fails to download or build, inspect the error output and retry once upstream AUR availability is restored.

### Manual wheel installation (without PKGBUILD)

After installing the prerequisites above (plus any optional [external dependencies](#dependencies) you need):

```sh
git clone https://github.com/Icael-dev/HelysIum-cli.git
cd HelysIum-cli
python -m build --wheel --no-isolation
sudo python -m installer dist/*.whl
sudo cp completions/_helysium /usr/share/zsh/site-functions/_helysium
```

### Additional steps

#### Auto folder colour theming

For automatic Papirus folder icon colour syncing, install `papirus-icon-theme` and
[`papirus-folders`](https://github.com/PapirusDevelopmentTeam/papirus-folders).

No `sudo` or `sudoers` configuration is required: the CLI automatically maintains a user-space
XDG icon overlay under `${XDG_DATA_HOME:-$HOME/.local/share}/icons/` (`Papirus`, `Papirus-Dark`,
and `Papirus-Light`) and runs `papirus-folders` directly on that user overlay without modifying
`/usr/share/icons`.

#### Chromium-based browser theming

Writing enterprise policy files under `/etc/.../policies/managed` with elevated privileges has
been removed for security reasons. No `sudoers` rules are required; browsers follow the desktop
colour scheme exposed via `dconf` and the XDG Desktop Portal.

## Usage

All subcommands/options can be explored via the help flag.

```
$ helysium -h
usage: helysium [-h] [-v] COMMAND ...

Main control script for the HelysIum dotfiles

options:
  -h, --help     show this help message and exit
  -v, --version  print the current version

subcommands:
  valid subcommands

  COMMAND        the subcommand to run
    shell        start or message the shell
    toggle       toggle a special workspace
    scheme       manage the colour scheme
    screenshot   take a screenshot
    record       start a screen recording
    clipboard    open clipboard history
    emoji        emoji/glyph utilities
    wallpaper    manage the wallpaper
    resizer      window resizer daemon
    install      install the HelysIum dotfiles
    update       update the HelysIum dotfiles
    uninstall    safely uninstall HelysIum components or packages
    doctor       diagnose the HelysIum environment, dependencies, and configuration
```

### User templates

Custom user templates can be defined in `~/.config/helysium/templates/`.

#### Template syntax

`{{ <color>.<format> }}`

- `<color>` is a theme color role derived from the Material You color system (e.g. `primary`, `secondary`, `background`)
- `<format>` is the output format: `hex`, `rgb`, `hsl`, or a single channel (`red`, `green`, `blue`, `hue`, `saturation`, `lightness`)

#### Examples

- `{{ primary.hex }}` outputs `3f4ba2`
- `{{ primary.rgb }}` outputs `rgb(193, 132, 207)`
- `{{ primary.red }}` outputs `193`
- `{{ primary.hsl }}` outputs `hsl(268,41%,66%)`
- `{{ primary.hue }}` outputs `268`

Output files are written to `~/.local/state/helysium/theme/`. You can symlink them to your desired locations.

## Configuring

All configuration options are in `~/.config/helysium/cli.json`.

<details><summary>Example configuration</summary>

```json
{
    "record": {
        "extraArgs": []
    },
    "wallpaper": {
        "postHook": "echo $WALLPAPER_PATH $SCHEME_NAME $SCHEME_FLAVOUR $SCHEME_MODE $SCHEME_VARIANT $SCHEME_COLOURS"
    },
    "theme": {
        "enableTerm": true,
        "enableHypr": true,
        "enableDiscord": true,
        "enableSpicetify": true,
        "enablePandora": true,
        "enableFuzzel": true,
        "enableBtop": true,
        "enableNvtop": true,
        "enableHtop": true,
        "enableGtk": true,
        "enableQt": true,
        "enableWarp": true,
        "enableChromium": false,
        "enableZed": true,
        "enableCava": true,
        "iconTheme": "Papirus-Dark",
        "iconThemeLight": "Papirus-Light",
        "iconThemeDark": "Papirus-Dark",
        "postHook": "echo $SCHEME_NAME $SCHEME_FLAVOUR $SCHEME_MODE $SCHEME_VARIANT $SCHEME_COLOURS"
    },
    "toggles": {
        "communication": {
            "equibop": {
                "enable": true,
                "match": [{ "class": "equibop" }],
                "command": ["equibop"],
                "move": true
            },
            "whatsapp": {
                "enable": true,
                "match": [{ "class": "whatsapp" }],
                "move": true
            }
        },
        "music": {
            "spotify": {
                "enable": true,
                "match": [{ "class": "Spotify" }, { "initialTitle": "Spotify" }, { "initialTitle": "Spotify Free" }],
                "command": ["spicetify", "watch", "-s"],
                "move": true
            },
            "feishin": {
                "enable": true,
                "match": [{ "class": "feishin" }],
                "move": true
            }
        },
        "sysmon": {
            "btop": {
                "enable": true,
                "match": [{ "class": "btop", "title": "btop", "workspace": { "name": "special:sysmon" } }],
                "command": ["kitty", "--class", "btop", "--title", "btop", "btop"]
            }
        },
        "todo": {
            "todoist": {
                "enable": true,
                "match": [{ "class": "Todoist" }],
                "command": ["todoist"],
                "move": true
            }
        }
    },
    "dots": {
        "url": "https://github.com/Icael-dev/HelysIum-dotfiles.git",
        "branch": "develop"
    }
}
```

</details>

## Versioning and Releases

`src/helysium/_version.py` (`__version__`) is the **single source of truth** for the application version.
`pyproject.toml` reads it dynamically via `[tool.hatch.version] path = "src/helysium/_version.py"`, and
`helysium --version` displays it directly (from installed distribution metadata, falling back to `_version.py`).

### Version bump rules

- **Bug fix (patch)**: increment the patch number (`0.1.0` -> `0.1.1`) and reset `pkgrel=1`.
- **Backwards-compatible feature (minor)**: increment the minor number (`0.1.1` -> `0.2.0`) and reset `pkgrel=1`.
- **Breaking change (major)**: increment the major number (`0.x.y` -> `1.0.0`) and reset `pkgrel=1`.
- **Arch packaging-only change (`PKGBUILD` without application version change)**: keep `pkgver` and increment `pkgrel` (`1` -> `2`).
- **Docs-only or test-only changes** with no impact on the installed package: do **not** bump the version.

### Files to update on a publishable change

1. `src/helysium/_version.py` — update `__version__ = "X.Y.Z"`.
2. `packaging/arch/PKGBUILD` — update `pkgver=X.Y.Z` and `pkgrel=1` (or bump `pkgrel` only for packaging-only fixes).

Both `packaging/arch/PKGBUILD` (`build()`) and `tests/test_m24_traceback_and_version.py` enforce that `pkgver` matches `src/helysium/_version.py`.

### Verification and release checklist

1. Run the test suite: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -B -m unittest discover -s tests`.
2. Verify `helysium --version` reports the expected `HelysIum-cli: X.Y.Z`.
3. Rebuild and install via `./install.sh` (which runs `makepkg -Cfsi` to guarantee a clean rebuild) and verify `pacman -Q helysium-cli` matches `X.Y.Z-<pkgrel>`.
4. Tag (`vX.Y.Z`) and publish the release manually once verified.

## Testing

Run the Python security and unit test suite:

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
```
