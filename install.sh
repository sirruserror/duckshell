#!/usr/bin/env bash
# duckshell — Niri shell/dotfiles installer for Arch Linux.
# Usage: ./install.sh [--dry-run] [--no-deps] [--no-backup] [--no-reload]
set -euo pipefail

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
HOME_DIR="${HOME:?HOME is not set}"

DRY_RUN=0
NO_DEPS=0
NO_BACKUP=0
NO_RELOAD=0

usage() {
    cat <<'EOF'
Usage: ./install.sh [options]

Installs the duckshell Niri shell configs and helper scripts into $HOME.

Options:
  --dry-run, -n    Show what would be installed without changing files
  --no-deps        Do not install missing Arch packages or user-local Blueman
  --no-backup      Do not back up existing files before overwriting
  --no-reload      Do not reload Waybar/SwayNC or validate the Niri config
  -h, --help       Show this help

Existing files under $HOME are backed up to
~/.local/state/duckshell/backup-<timestamp>/ unless --no-backup is used.
EOF
}

while (($#)); do
    case "$1" in
        --dry-run|-n) DRY_RUN=1 ;;
        --no-deps) NO_DEPS=1 ;;
        --no-backup) NO_BACKUP=1 ;;
        --no-reload) NO_RELOAD=1 ;;
        -h|--help) usage; exit 0 ;;
        *) printf 'Unknown option: %s\n\n' "$1" >&2; usage >&2; exit 2 ;;
    esac
    shift
done

say() { printf '==> %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

run_step() {
    if (( DRY_RUN )); then
        info "[dry-run] $*"
    else
        "$@"
    fi
}

TMP_DIRS=()
cleanup() {
    local dir
    for dir in "${TMP_DIRS[@]:-}"; do
        if [[ -n "$dir" ]]; then
            rm -rf -- "$dir"
        fi
    done
    return 0
}
trap cleanup EXIT

# ── Dependencies ────────────────────────────────────────────────────────────
DEPS=(
    niri waybar swaync swayosd swayidle fuzzel kitty
    cliphist wl-clipboard grim slurp wf-recorder matugen
    networkmanager bluez bluez-utils polkit polkit-kde-agent
    gtk3 gtk4 gtk-layer-shell gtk4-layer-shell
    python python-gobject python-cairo python-dbus pam libnotify
    xdg-utils desktop-file-utils xdg-desktop-portal xdg-desktop-portal-gtk
    wireplumber pipewire-pulse libnm curl tar zstd glib2
    ttf-iosevka-nerd noto-fonts noto-fonts-emoji bibata-cursor-theme
    xwayland-satellite kwallet kwallet-pam thunar playerctl git
)

install_dependencies() {
    command -v pacman >/dev/null 2>&1 || {
        warn "pacman not found; skipping package checks. See README.md for dependencies."
        return 0
    }
    local missing=() pkg
    for pkg in "${DEPS[@]}"; do
        if pacman -Qq "$pkg" >/dev/null 2>&1 || command -v "$pkg" >/dev/null 2>&1; then
            continue
        fi
        missing+=("$pkg")
    done
    if ((${#missing[@]} == 0)); then
        info "All Arch dependencies are installed."
        return 0
    fi
    say "Missing packages: ${missing[*]}"
    if (( NO_DEPS )); then
        warn "Skipping package installation (--no-deps)."
        return 0
    fi
    if (( DRY_RUN )); then
        info "[dry-run] sudo pacman -S --needed ${missing[*]}"
        return 0
    fi
    command -v sudo >/dev/null 2>&1 || die "sudo is required to install packages; rerun with --no-deps"
    sudo pacman -S --needed --noconfirm "${missing[@]}" ||
        die "Package installation failed. Install missing packages manually or rerun with --no-deps."
}

# Blueman is installed user-locally from the official Arch package when the
# system package is not available. Niri Settings uses blueman.bluez as its
# BlueZ D-Bus backend.
ensure_blueman() {
    local opt="$HOME_DIR/.local/opt/blueman"
    if [[ -f "$opt/usr/share/blueman/ui/manager-main.ui" ]]; then
        info "Blueman runtime already installed at $opt"
        return 0
    fi
    if (( NO_DEPS )); then
        warn "Blueman runtime missing at $opt (skipped by --no-deps)."
        return 0
    fi
    if (( DRY_RUN )); then
        info "[dry-run] download Arch blueman package and extract to $opt"
        return 0
    fi
    command -v pacman >/dev/null 2>&1 || die "pacman is required to fetch the blueman package"
    command -v curl >/dev/null 2>&1 || die "curl is required to fetch the blueman package"
    command -v tar >/dev/null 2>&1 || die "tar is required to extract the blueman package"
    local tmp url pkgfile= site_const pyver pkg_pyver
    tmp="$(mktemp -d)"
    TMP_DIRS+=("$tmp")
    url="$(pacman -Sp blueman 2>/dev/null | tail -n1)"
    [[ -n "$url" ]] || die "could not resolve the blueman package download URL"
    say "Downloading Blueman package (user-local install)"
    curl -fL --retry 2 -o "$tmp/blueman.pkg.tar.zst" "$url" ||
        die "failed to download $url"
    mkdir -p "$opt"
    tar --zstd -xf "$tmp/blueman.pkg.tar.zst" -C "$opt" \
        --exclude='*.pyc' --exclude='__pycache__'
    site_const="$(find "$opt/usr/lib" -maxdepth 4 -path '*/site-packages/blueman/Constants.py' -print -quit)"
    [[ -n "$site_const" ]] || die "blueman package layout changed: Constants.py not found"
    python3 - "$site_const" <<'PY'
import sys

path = sys.argv[1]
with open(path) as handle:
    text = handle.read()
old = (
    'PREFIX = "/usr"\n'
    'BIN_DIR = "/usr/bin"\n'
    'LOCALEDIR = "/usr/share/locale"\n'
    'ICON_PATH = "/usr/share/icons"\n'
    'PIXMAP_PATH = "/usr/share/blueman/pixmaps"\n'
    'UI_PATH = "/usr/share/blueman/ui"\n'
)
new = (
    'import os\n'
    '_prefix = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../.."))\n'
    'PREFIX = _prefix\n'
    'BIN_DIR = os.path.join(_prefix, "bin")\n'
    'LOCALEDIR = os.path.join(_prefix, "share/locale")\n'
    'ICON_PATH = os.path.join(_prefix, "share/icons")\n'
    'PIXMAP_PATH = os.path.join(_prefix, "share/blueman/pixmaps")\n'
    'UI_PATH = os.path.join(_prefix, "share/blueman/ui")\n'
)
if old in text:
    text = text.replace(old, new)
    with open(path, "w") as handle:
        handle.write(text)
elif "BIN_DIR = os.path.join" not in text:
    raise SystemExit("unexpected blueman Constants.py layout")
PY
    pyver="$(python3 -c 'import sys; print("python%d.%d" % sys.version_info[:2])')"
    pkg_pyver="$(basename "$(dirname "$(dirname "$(dirname "$site_const")")")")"
    if [[ -n "$pkg_pyver" && "$pkg_pyver" != "$pyver" && ! -e "$opt/usr/lib/$pyver" ]]; then
        ln -s "$pkg_pyver" "$opt/usr/lib/$pyver"
    fi
    mkdir -p "$HOME_DIR/.local/share/glib-2.0/schemas"
    glib-compile-schemas --strict --targetdir "$HOME_DIR/.local/share/glib-2.0/schemas" \
        "$opt/usr/share/glib-2.0/schemas"
    info "Blueman installed user-locally; wrappers are in ~/.local/bin."
}

# ── Installation helpers ────────────────────────────────────────────────────
BACKUP_DIR="$HOME_DIR/.local/state/duckshell/backup-$(date +%Y%m%d-%H%M%S)"
BACKED_UP=0

backup_file() {
    local dest="$1" rel
    [[ -e "$dest" || -L "$dest" ]] || return 0
    (( NO_BACKUP )) && return 0
    rel="${dest#"$HOME_DIR"/}"
    mkdir -p "$BACKUP_DIR/$(dirname -- "$rel")"
    cp -a -- "$dest" "$BACKUP_DIR/$rel"
    BACKED_UP=$((BACKED_UP + 1))
}

render_file() {
    local src="$1" dest="$2" safe_home
    if (( DRY_RUN )); then
        info "install ${dest#"$HOME_DIR"/}"
        return 0
    fi
    if [[ -L "$src" ]]; then
        backup_file "$dest"
        mkdir -p "$(dirname -- "$dest")"
        rm -f -- "$dest"
        ln -s -- "$(readlink "$src")" "$dest"
        return 0
    fi
    backup_file "$dest"
    mkdir -p "$(dirname -- "$dest")"
    if LC_ALL=C grep -Iq . "$src" 2>/dev/null; then
        safe_home="${HOME_DIR//&/\\&}"
        safe_home="${safe_home//|/\\|}"
        sed "s|/home/tuff|$safe_home|g" "$src" >"$dest"
    else
        cp -- "$src" "$dest"
    fi
    if [[ "$src" == "$REPO_DIR/local/bin/"* || -x "$src" ]]; then
        chmod 755 -- "$dest"
    else
        chmod 644 -- "$dest"
    fi
}

install_tree() {
    local src_tree="$1" dest_tree="$2" src_root="$REPO_DIR/$1" src rel dest
    [[ -d "$src_root" ]] || die "missing repo directory: $src_tree"
    while IFS= read -r -d '' src; do
        rel="${src#"$src_root"/}"
        dest="$HOME_DIR/$dest_tree/$rel"
        render_file "$src" "$dest"
    done < <(find "$src_root" \( -type f -o -type l \) -print0 | sort -z)
}

# ── Main ────────────────────────────────────────────────────────────────────
header() {
    say "duckshell dotfiles"
    info "repo:    $REPO_DIR"
    info "target:  $HOME_DIR"
    if (( DRY_RUN )); then
        info "mode:    dry-run (no changes will be written)"
    fi
}

install_dependencies
ensure_blueman

header
say "Installing configs"
install_tree "config" ".config"
say "Installing helper scripts"
install_tree "local/bin" ".local/bin"
say "Installing local applications, D-Bus services, icons and schemas"
install_tree "local/share" ".local/share"

# Runtime wallpaper selection files (kept if the user already has one).
if (( ! DRY_RUN )); then
    main_file="$HOME_DIR/.config/niri/.current-wallpaper-main"
    side_file="$HOME_DIR/.config/niri/.current-wallpaper-side"
    if [[ ! -f "$main_file" && -f "$HOME_DIR/.config/niri/wallpapers/library/aurora-swan-main.png" ]]; then
        printf '%s\n' "$HOME_DIR/.config/niri/wallpapers/library/aurora-swan-main.png" >"$main_file"
    fi
    if [[ ! -f "$side_file" && -f "$HOME_DIR/.config/niri/wallpapers/library/aurora-swan-side.png" ]]; then
        printf '%s\n' "$HOME_DIR/.config/niri/wallpapers/library/aurora-swan-side.png" >"$side_file"
    fi
fi

# Compile Blueman GSettings schemas when glib-compile-schemas is available.
if command -v glib-compile-schemas >/dev/null 2>&1 &&
   [[ -f "$HOME_DIR/.local/share/glib-2.0/schemas/org.blueman.gschema.xml" ]]; then
    run_step glib-compile-schemas --strict \
        --targetdir "$HOME_DIR/.local/share/glib-2.0/schemas" \
        "$HOME_DIR/.local/share/glib-2.0/schemas"
fi

if command -v update-desktop-database >/dev/null 2>&1; then
    if ! run_step update-desktop-database "$HOME_DIR/.local/share/applications" >/dev/null 2>&1; then
        warn "update-desktop-database could not refresh ~/.local/share/applications"
    fi
fi

if (( ! DRY_RUN && BACKED_UP > 0 )); then
    say "Backed up $BACKED_UP existing file(s) to $BACKUP_DIR"
fi

if (( ! NO_RELOAD && ! DRY_RUN )); then
    say "Validating and reloading"
    if command -v niri >/dev/null 2>&1; then
        if niri validate >/dev/null 2>&1; then
            info "niri config valid"
        else
            warn "niri validate failed; inspect ~/.config/niri/config.kdl"
        fi
    fi
    if pgrep -x waybar >/dev/null 2>&1; then
        pkill -SIGUSR2 -x waybar 2>/dev/null || true
        info "Reloaded Waybar"
    fi
    if pgrep -x swaync >/dev/null 2>&1 && command -v swaync-client >/dev/null 2>&1; then
        swaync-client --reload-css >/dev/null 2>&1 || true
        info "Reloaded SwayNC CSS"
    fi
    info "Log out and back in (or restart niri) to start the updated shell."
fi

say "Done."
cat <<EOF

What's next:
  - Press Mod+N for the Control Centre, Mod+A for Spotlight, Mod+Alt+S for Settings.
  - Edit monitors via Settings → Monitors or ~/.config/niri/monitors.json.
  - Bluetooth: open Settings → Bluetooth or run: blueman-manager
  - Optional: create ~/.config/power-menu/user.json and avatar.png to personalize
    the power menu.
EOF
