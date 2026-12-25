# duckshell — Niri Dotfiles

A monochrome, animated shell built for [Niri](https://github.com/YaLTeR/niri) on Arch Linux. Everything here is config plus small Python/Gtk helpers — no forks, no compositor patches.

The shell uses a frosted-glass layer language: blurred overlays, gradient borders, monochrome Material colours generated from the current wallpaper with `matugen`.

## What's in the shell

- **Niri** (`config/niri/config.kdl`) — gaps, gradient focus rings, layer blur rules, key bindings, autostart, idle/lock wiring.
- **Waybar** (`config/waybar/`) — top bar with Arch launcher, workspaces, taskbar, CPU/memory/temperature, network, Bluetooth, audio, battery, tray, clock, power menu.
- **Spotlight** (`config/spotlight/`) — animated macOS-style app launcher on `Mod+A` / `Mod+D`, fuzzy search, icons, MRU history, selection animation.
- **Control Centre** (`config/control-center/`) — slide-in panel with audio, brightness, Wi-Fi, Bluetooth shortcuts, power actions.
- **Power Menu** (`config/power-menu/`) — full-screen blurred overlay with avatar, lock, suspend, reboot, shutdown.
- **Lock Screen** (`config/niri-lock/`) — KDE-style layered lock screen with clock, avatar, PAM auth, session buttons.
- **Niri Settings** (`config/niri-settings/`) — GUI for wallpaper, user, desktop, idle/lock, notifications, terminal/launcher, crosshair, monitors, network, Bluetooth, performance, system services, apps, startup apps, email and local AI.
- **Parallax Wallpaper** (`config/niri-wallpaper/`) — cursor-reactive wallpaper renderer for every monitor; replaces `awww` at runtime.
- **Local AI overlay** (`config/niri-ai/`) — optional overlay talking to a local Ollama endpoint.
- **Crosshair overlay** (`config/niri-crosshair/`) — click-through crosshair on `Mod+Alt+C`.
- **Screen recording** (`local/bin/screen-record`) — `Mod+Shift+O` toggles `wf-recorder` (VAAPI with libx264 fallback) and PipeWire audio.
- **Screenshots / clipboard** — `Mod+Shift+S` region screenshot to clipboard; `Mod+Shift+C` clipboard picker.
- **Theming** (`config/matugen/`) — generates CSS/INI for Waybar, Fuzzel, Kitty, SwayNC, SwayOSD, power menu, settings, lock screen and local AI.
- **Blueman backend** (`local/bin/blueman-*`, `local/share/dbus-1/`) — Bluetooth Manager runs user-locally; Niri Settings uses Blueman's `blueman.bluez` backend for BlueZ D-Bus instead of shelling out to `bluetoothctl`.

## Requirements

- **Arch Linux x86_64** (uses `pacman` for dependency installation)
- **Niri** running as a Wayland session
- Python 3 with `python-gobject`, `python-cairo`, `pam`; GTK 3, GTK 4, `gtk-layer-shell`, `gtk4-layer-shell`
- Waybar, SwayNC, SwayOSD, Swayidle, Fuzzel, Kitty, Cliphist, wl-clipboard, grim, slurp, wf-recorder, Matugen
- NetworkManager, BlueZ, Polkit, WirePlumber/PipeWire, libnotify, xdg-utils
- Fonts: Iosevka Nerd Font, Noto fonts, Bibata cursor theme (optional but used by the Niri config)

`install.sh` checks these Arch packages and installs missing ones with `pacman`:

```
niri waybar swaync swayosd swayidle fuzzel kitty cliphist wl-clipboard
grim slurp wf-recorder matugen networkmanager bluez bluez-utils
polkit polkit-kde-agent gtk3 gtk4 gtk-layer-shell gtk4-layer-shell
python python-gobject python-cairo python-dbus pam libnotify
xdg-utils desktop-file-utils xdg-desktop-portal xdg-desktop-portal-gtk
wireplumber pipewire-pulse libnm curl tar zstd glib2
ttf-iosevka-nerd noto-fonts noto-fonts-emoji bibata-cursor-theme
xwayland-satellite kwallet kwallet-pam thunar playerctl git
```

Optional: `waterfox` (bound to `Mod+B`), Steam and game launchers (`local/bin/game-launch`), and any local AI runtime configured in `config/niri-ai/config.json`.

## Install

```bash
git clone <your-repo-url> duckshell
cd duckshell
chmod +x install.sh
./install.sh --dry-run    # inspect what will be installed
./install.sh              # install configs, scripts, Blueman runtime, deps
```

The installer:

1. Checks/installs missing Arch packages (unless `--no-deps`).
2. Downloads the official Arch `blueman` package and installs it user-locally under `~/.local/opt/blueman` if missing.
3. Backs up any existing files to `~/.local/state/duckshell/backup-<timestamp>/`.
4. Copies configs into `~/.config/`, scripts into `~/.local/bin/`, plus desktop entries, D-Bus services, icon and schema XML into `~/.local/share/`.
5. Rewrites `/home/tuff` paths to your `$HOME` in installed text files.
6. Compiles the Blueman GSettings schema and updates the desktop database.
7. Validates the Niri config and reloads Waybar/SwayNC when running.

Log out and back in (or restart Niri) after the first install so the new `spawn-at-startup` services and key bindings load.

### Installer options

| Option | Effect |
|---|---|
| `--dry-run`, `-n` | Print planned actions without writing |
| `--no-deps` | Skip Arch package installation and Blueman runtime download |
| `--no-backup` | Do not back up overwritten files |
| `--no-reload` | Do not validate Niri or reload Waybar/SwayNC |

## Key bindings (defaults)

| Keys | Action |
|---|---|
| `Mod+Return` | Kitty terminal |
| `Mod+A` / `Mod+D` | Spotlight launcher |
| `Mod+E` | Thunar file manager |
| `Mod+B` | Waterfox browser |
| `Mod+Q` | Close window |
| `Mod+Shift+E` | Quit Niri |
| `Mod+Escape` / `Mod+P` | Power menu |
| `Mod+N` / `Mod+Shift+N` | Control Centre |
| `Mod+Shift+C` | Clipboard history |
| `Mod+Shift+S` | Region screenshot → clipboard |
| `Mod+Shift+O` | Toggle screen recording |
| `Mod+Shift+X` | Local AI overlay |
| `Mod+Alt+S` | Niri Settings |
| `Mod+Alt+W` | Wallpaper switcher |
| `Mod+Alt+U` | User settings |
| `Mod+Alt+M` | Monitor settings |
| `Mod+Alt+D` | Desktop settings |
| `Mod+Alt+I` | Idle & lock settings |
| `Mod+Alt+N` | Notification settings |
| `Mod+Alt+T` | Terminal & launcher settings |
| `Mod+Alt+C` | Toggle crosshair |
| `Mod+L` | Lock screen |
| `Mod+O` | Overview |
| `XF86Audio*` / `XF86MonBrightness*` | Volume, media keys via SwayOSD |
| `Mod+Shift+Slash` | Hotkey overlay |

## Customization

### Monitors

`config/niri/monitors.json` contains the saved dynamic monitor layout for `DP-1` + `HDMI-A-1`. Edit it or use **Settings → Monitors** on different hardware. `apply-monitor-config` runs at Niri startup and applies entries for connected outputs only.

### Wallpapers

Wallpapers live in `~/.config/niri/wallpapers/library/`. The parallax renderer reads:

- `~/.config/niri/.current-wallpaper-main` (landscape outputs)
- `~/.config/niri/.current-wallpaper-side` (vertical outputs)

Use **Settings → Wallpaper** or `wallpaper-set`. `theme-refresh` regenerates the monochrome palette with Matugen.

### Power menu identity

Create `~/.config/power-menu/user.json` and `~/.config/power-menu/avatar.png` to show your name/handle and avatar. Without them the power menu falls back to Git/system user info.

```json
{"name": "Your Name", "handle": "@yourhandle"}
```

### Bluetooth

Settings → Bluetooth uses Blueman's D-Bus backend. **Open Bluetooth Manager** launches `blueman-manager`; the applet starts on demand and is cleaned up when the manager closes.

Controller pairing is handled with an `org.bluez.Agent1` D-Bus agent registered with `NoInputNoOutput` capability. Pairable mode is required for outgoing pairing; Discoverable is only needed when another device should find this PC. Some cheap USB Bluetooth adapters reset on discovery stop (`hci0: Opcode 0x2041 tx timeout`) — that is a firmware/USB issue outside this shell configuration.

### Local AI

`config/niri-ai/config.json` defaults to `http://127.0.0.1:11434` and model `bonsai-2:27b`. Edit it to match your local Ollama/server. The whisper model path is rewritten to `$HOME` during install; voice input is optional.

### Email & apps

Settings → Apps and Email use `xdg-mime`, `xdg-email`, desktop entries and Git config. No personal email is stored in this repository.

### Blueman / user-local packages

Blueman is installed under `~/.local/opt/blueman` with wrapper scripts in `~/.local/bin/`. If you later switch to the system `blueman` package, either remove `~/.local/bin/blueman-*` + `~/.local/opt/blueman` and change Niri Settings' backend path, or keep the user-local copy (it has no root dependency).

## Repository layout

```
config/                 → ~/.config/
  niri/                 compositor config, monitors, wallpapers
  waybar/               bar config, CSS, palette
  spotlight/            app launcher
  control-center/       quick settings panel
  power-menu/           session overlay
  niri-lock/            lock screen
  niri-settings/        full settings GUI
  niri-wallpaper/       parallax wallpaper daemon
  niri-ai/              local AI overlay
  niri-anim/            shared GTK animation helpers
  niri-crosshair/       crosshair overlay
  matugen/              palette templates
  fuzzel/ kitty/ swaync/ swayosd/ swayidle/ swaylock/  theme/configs
  environment.d/        gaming env vars
local/bin/              → ~/.local/bin/
local/share/            → ~/.local/share/ (applications, dbus-1, icons, schemas)
install.sh              installer
```

## Notes

- `install.sh` is idempotent; existing files are backed up on every run unless `--no-backup`.
- Runtime/private files (`power-menu/user.json`, `avatar.png`, `niri-settings/email.json`, wallpaper thumbs, caches) are ignored by Git.
- The Niri config spawns `swaync`, `swayosd-server`, `swayidle`, `waybar`, `xwayland-satellite`, `kwallet` components and the user-local helpers. Remove entries you do not want in `config/niri/config.kdl`.
- `config/niri/config.kdl` and Waybar CSS expect the paths in this repo to be installed by `install.sh`; scripts reference `$HOME` at runtime.

## Uninstall

Remove installed files and restore backups manually if needed:

```bash
# review backup
ls ~/.local/state/duckshell/
# remove this shell's scripts and configs (example)
rm -rf ~/.config/{niri,waybar,spotlight,control-center,power-menu,niri-lock,niri-settings,niri-wallpaper,niri-anim,niri-crosshair,niri-ai,matugen,fuzzel,kitty,swaync,swayosd,swayidle,swaylock}
rm -f ~/.local/bin/{spotlight,niri-settings,niri-lock,...}
```

Then reinstall your previous config from the backup directory.
