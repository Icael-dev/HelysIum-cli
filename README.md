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

### Arch Linux

`helysium-cli` is packaged via the local Arch Linux [`packaging/arch/PKGBUILD`](packaging/arch/PKGBUILD)
(not yet published on the AUR). Clone the repository and build/install locally with `makepkg -si`:

```sh
git clone -b develop https://github.com/Icael-dev/HelysIum-cli.git
cd HelysIum-cli/packaging/arch
makepkg -si
```

### Manual installation

Install all [dependencies](#dependencies), then install
[`python-build`](https://github.com/pypa/build),
[`python-installer`](https://github.com/pypa/installer),
[`python-hatchling`](https://hatch.pypa.io/latest/config/build/),
[`python-hatch-vcs`](https://github.com/ofek/hatch-vcs) and
`python-wheel`.

e.g. via an AUR helper (`yay`):

```sh
yay -S python-pillow python-materialyoucolor libnotify swappy grim dart-sass wl-clipboard slurp gpu-screen-recorder ffmpeg glib2 dconf psmisc cliphist fuzzel python-build python-installer python-hatchling python-hatch-vcs python-wheel
```

Now, clone the repo, `cd` into it, build the wheel (setting `SETUPTOOLS_SCM_PRETEND_VERSION` if no `v*` Git tag is present)
and install it via `python -m installer dist/*.whl`. Then, to install the `zsh`
completions, copy the `completions/_helysium` file to
`/usr/share/zsh/site-functions/_helysium`.

```sh
git clone -b develop https://github.com/Icael-dev/HelysIum-cli.git
cd HelysIum-cli
SETUPTOOLS_SCM_PRETEND_VERSION=0.1.0 python -m build --wheel --no-isolation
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

## Testing

Run the Python security and unit test suite:

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
```
