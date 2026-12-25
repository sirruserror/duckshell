#!/usr/bin/env python3
"""duckshell Spotlight — macOS Spotlight-style layer-shell launcher with animations."""
import configparser
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import time

import cairo
import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
gi.require_version("Gtk4LayerShell", "1.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Gtk4LayerShell, Pango

HOME = os.path.expanduser("~")
FUZZEL_INI = os.path.join(HOME, ".config/fuzzel/fuzzel.ini")
CACHE_DIR = os.path.join(HOME, ".cache/spotlight")
HISTORY_PATH = os.path.join(CACHE_DIR, "history")

WIDTH = 640
SEARCH_H = 64
ROW_H = 54
MAX_ROWS = 7
HEADER_H = 32
FOOTER_H = 34
EMPTY_H = 118
TOP_MARGIN = 150
ICON_SIZE = 32
HL_INSET = 3
MAX_MATCHES = 60
OPEN_MS = 340
CLOSE_MS = 190

DEFAULTS = {
    "font_family": "Iosevka Nerd Font",
    "icon_theme": "breeze-dark",
    "terminal": "kitty",
    "background": "#1f1f1fd9",
    "text": "#e2e2e2ff",
    "prompt": "#ffffffff",
    "placeholder": "#919191ff",
    "selection": "#ffffff2e",
}


def ease_out_cubic(t):
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 3


def ease_in_cubic(t):
    t = max(0.0, min(1.0, t))
    return t ** 3


def ease_out_expo(t):
    t = max(0.0, min(1.0, t))
    return 1.0 if t >= 1.0 else 1.0 - 2.0 ** (-10.0 * t)


# ── theme / config ───────────────────────────────────────────────────────────

def read_ini(path):
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str
    try:
        with open(path, encoding="utf-8") as handle:
            parser.read_file(handle)
    except OSError:
        pass
    return parser


def load_config():
    cfg = dict(DEFAULTS)
    parser = read_ini(FUZZEL_INI)
    include_path = parser.get("main", "include", fallback="").strip().strip('"').strip("'")
    if include_path:
        include_path = os.path.expanduser(include_path)
        if not os.path.isabs(include_path):
            include_path = os.path.join(os.path.dirname(FUZZEL_INI), include_path)
        if os.path.exists(include_path):
            included = read_ini(include_path)
            for section in included.sections():
                if not parser.has_section(section):
                    parser.add_section(section)
                for key, value in included.items(section):
                    parser.set(section, key, value)

    main = parser["main"] if parser.has_section("main") else {}
    colors = parser["colors"] if parser.has_section("colors") else {}
    font = main.get("font", "").split(":")[0].strip()
    if font:
        cfg["font_family"] = font
    cfg["icon_theme"] = main.get("icon-theme", cfg["icon_theme"]).strip('"').strip("'")
    cfg["terminal"] = main.get("terminal", cfg["terminal"]).strip('"').strip("'")
    for key, default_key in (
        ("background", "background"),
        ("text", "text"),
        ("prompt", "prompt"),
        ("placeholder", "placeholder"),
        ("selection", "selection"),
    ):
        cfg[key] = colors.get(key, cfg[default_key])
    return cfg


def parse_rgba(value, fallback):
    raw = (value or fallback).strip().lstrip("#")
    try:
        if len(raw) == 6:
            r, g, b = (int(raw[i:i + 2], 16) for i in (0, 2, 4))
            a = 1.0
        elif len(raw) == 8:
            r, g, b = (int(raw[i:i + 2], 16) for i in (0, 2, 4))
            a = int(raw[6:8], 16) / 255.0
        else:
            raise ValueError
    except ValueError:
        return parse_rgba(fallback, "#1f1f1fd9")
    return r / 255.0, g / 255.0, b / 255.0, a


def rgba_css(rgba, alpha=None):
    r, g, b, a = rgba
    if alpha is not None:
        a = alpha
    return f"rgba({round(r * 255)}, {round(g * 255)}, {round(b * 255)}, {a:.3f})"


def build_css(cfg):
    family = cfg["font_family"].replace('"', "")
    bg = parse_rgba(cfg["background"], DEFAULTS["background"])
    text = parse_rgba(cfg["text"], DEFAULTS["text"])
    prompt = parse_rgba(cfg["prompt"], DEFAULTS["prompt"])
    placeholder = parse_rgba(cfg["placeholder"], DEFAULTS["placeholder"])
    return f"""
window {{ background-color: transparent; }}
.card {{
    background-color: {rgba_css(bg, 0.72)};
    background-image: linear-gradient(180deg, rgba(255, 255, 255, 0.075), rgba(255, 255, 255, 0.018) 34%, rgba(255, 255, 255, 0.0));
    border: 1px solid rgba(255, 255, 255, 0.18);
    border-radius: 16px;
    box-shadow: inset 0 1px 0 0 rgba(255, 255, 255, 0.10);
}}
.search-entry {{
    background: transparent;
    border: none;
    box-shadow: none;
    outline: none;
    padding: 0;
    margin: 0;
    min-height: 0;
    color: {rgba_css(prompt)};
    caret-color: {rgba_css(prompt)};
    font-family: "{family}";
    font-size: 14.5pt;
    font-weight: 500;
}}
.search-entry > text > placeholder {{ color: {rgba_css(placeholder)}; }}
.search-entry selection {{ background-color: rgba(255, 255, 255, 0.24); color: #ffffff; }}
.keycap {{
    background-color: rgba(255, 255, 255, 0.07);
    border: 1px solid rgba(255, 255, 255, 0.14);
    border-radius: 6px;
    padding: 3px 8px;
    color: {rgba_css(text, 0.50)};
    font-family: "{family}";
    font-size: 8.5pt;
    font-weight: 600;
}}
.section {{
    color: {rgba_css(text, 0.44)};
    font-family: "{family}";
    font-size: 8.5pt;
    font-weight: 700;
}}
.app-row {{ background: transparent; padding: 0; margin: 0; }}
.row-name {{
    color: {rgba_css(text)};
    font-family: "{family}";
    font-size: 11.5pt;
    font-weight: 500;
}}
.row-sub {{
    color: {rgba_css(text, 0.50)};
    font-family: "{family}";
    font-size: 8.5pt;
}}
.row.selected .row-name {{ color: {rgba_css(prompt)}; }}
.row.selected .row-sub {{ color: rgba(255, 255, 255, 0.70); }}
.empty-title {{
    color: {rgba_css(text, 0.90)};
    font-family: "{family}";
    font-size: 11.5pt;
    font-weight: 500;
}}
.empty-sub {{
    color: {rgba_css(placeholder)};
    font-family: "{family}";
    font-size: 9pt;
}}
.footer {{
    border-top: 1px solid rgba(255, 255, 255, 0.08);
    font-family: "{family}";
    font-size: 8.5pt;
}}
.footer-hint {{
    color: {rgba_css(text, 0.42)};
    font-family: "{family}";
    font-size: 8.5pt;
}}
list {{ background: transparent; }}
list > row {{ background: transparent; }}
"""


# ── app discovery ───────────────────────────────────────────────────────────

def unescape(value):
    return (
        value.replace("\\s", " ")
        .replace("\\n", "\n")
        .replace("\\t", "\t")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
    )


def parse_bool(value, default):
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def parse_desktop_file(path):
    entry = {}
    in_entry = False
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for raw_line in handle:
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("[") and line.endswith("]"):
                    in_entry = line == "[Desktop Entry]"
                    continue
                if not in_entry or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                if key not in entry:
                    entry[key] = unescape(value.strip())
    except OSError:
        return None
    return entry


def locale_candidates():
    lang = os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or ""
    lang = lang.split(".")[0]
    candidates = []
    if lang:
        candidates.extend((lang, lang.split("_")[0], lang.replace("_", "-")))
    return candidates


def localized(entry, key):
    for locale in locale_candidates():
        value = entry.get(f"{key}[{locale}]")
        if value:
            return value
    return entry.get(key, "")


def desktop_dirs():
    data_home = os.environ.get("XDG_DATA_HOME", os.path.join(HOME, ".local/share"))
    dirs = [
        os.path.join(data_home, "applications"),
        os.path.join(HOME, ".local/share/flatpak/exports/share/applications"),
        "/usr/local/share/applications",
        "/usr/share/applications",
        "/var/lib/flatpak/exports/share/applications",
    ]
    for extra in os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":"):
        if extra:
            candidate = os.path.join(extra, "applications")
            if candidate not in dirs:
                dirs.append(candidate)
    return dirs


def current_desktops():
    return {part.lower() for part in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":") if part}


def load_apps():
    apps = []
    seen_ids = set()
    desktops = current_desktops()
    for directory in desktop_dirs():
        if not os.path.isdir(directory):
            continue
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            continue
        for name in names:
            if not name.endswith(".desktop") or name in seen_ids:
                continue
            seen_ids.add(name)
            entry = parse_desktop_file(os.path.join(directory, name))
            if not entry or entry.get("Type", "Application") != "Application":
                continue
            if parse_bool(entry.get("NoDisplay"), False) or parse_bool(entry.get("Hidden"), False):
                continue
            only = [item.lower() for item in entry.get("OnlyShowIn", "").split(";") if item]
            if only and desktops and not desktops.intersection(only):
                continue
            not_show = [item.lower() for item in entry.get("NotShowIn", "").split(";") if item]
            if not_show and desktops.intersection(not_show):
                continue
            try_exec = entry.get("TryExec", "").strip()
            if try_exec and shutil.which(try_exec) is None:
                continue
            app_name = localized(entry, "Name").strip()
            exec_line = entry.get("Exec", "").strip()
            if not app_name or not exec_line:
                continue
            apps.append({
                "id": name,
                "path": os.path.join(directory, name),
                "name": app_name,
                "generic": localized(entry, "GenericName").strip(),
                "comment": localized(entry, "Comment").strip(),
                "keywords": entry.get("Keywords", "").replace(";", " "),
                "icon": entry.get("Icon", "").strip(),
                "exec": exec_line,
                "terminal": parse_bool(entry.get("Terminal"), False),
                "cwd": entry.get("Path", "").strip(),
            })
    return apps


def load_history():
    try:
        with open(HISTORY_PATH, encoding="utf-8") as handle:
            return [line.strip() for line in handle if line.strip()]
    except OSError:
        return []


def save_history(app_id):
    history = [item for item in load_history() if item != app_id]
    history.insert(0, app_id)
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(HISTORY_PATH, "w", encoding="utf-8") as handle:
            handle.write("\n".join(history[:50]) + "\n")
    except OSError:
        pass


def fuzzy_score(token, text):
    if not text:
        return None
    direct = text.find(token)
    if direct >= 0:
        return 120 - min(direct, 60)
    pos = 0
    prev = -2
    score = 0
    for char in token:
        index = text.find(char, pos)
        if index < 0:
            return None
        if index == prev + 1:
            score += 8
        elif index > prev + 1:
            score -= min(index - prev - 1, 5)
        prev = index
        pos = index + 1
    return score


def score_app(app, tokens):
    name = app["name"].lower()
    generic = app["generic"].lower()
    keywords = app["keywords"].lower()
    comment = app["comment"].lower()
    total = 0
    for token in tokens:
        if name == token:
            score = 1000
        elif name.startswith(token):
            score = 850
        elif any(word.startswith(token) for word in name.split()):
            score = 780
        elif token in name:
            score = 700 - min(name.index(token), 50)
        elif any(word.startswith(token) for word in generic.split()):
            score = 600
        elif token in generic:
            score = 560 - min(generic.index(token), 40)
        elif token in keywords:
            score = 500 - min(keywords.index(token), 40)
        elif token in comment:
            score = 440 - min(comment.index(token), 40)
        else:
            fuzzy = fuzzy_score(token, name)
            if fuzzy is None or fuzzy < 12:
                return None
            score = fuzzy
        total += score
    return total


def ranked_apps(apps, query, history):
    tokens = [token for token in query.lower().split() if token]
    mru = {app_id: index for index, app_id in enumerate(history)}
    fallback_rank = len(history) + 1000
    scored = []
    for app in apps:
        if tokens:
            score = score_app(app, tokens)
            if score is None:
                continue
        else:
            score = 0
        scored.append((-score, mru.get(app["id"], fallback_rank), app["name"].lower(), app))
    scored.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in scored[:MAX_MATCHES]]


def expand_exec(app, terminal):
    try:
        parts = shlex.split(app["exec"])
    except ValueError:
        parts = app["exec"].split()
    command = []
    for part in parts:
        if part == "%c":
            command.append(app["name"])
            continue
        if part == "%k":
            command.append(app["path"])
            continue
        if part == "%i":
            if app["icon"]:
                command.extend(("--icon", app["icon"]))
            continue
        if re.fullmatch(r"%[fFuUdDnNvm]", part):
            continue
        value = part.replace("%%", "\0")
        value = value.replace("%c", app["name"]).replace("%k", app["path"])
        value = re.sub(r"%[fFuUdDnNickvm]", "", value).replace("\0", "%")
        if value:
            command.append(value)
    if not command:
        return None
    if app["terminal"]:
        terminal_cmd = shlex.split(terminal) if terminal else ["kitty"]
        command = terminal_cmd + command
    return command


def launch_app(app, terminal):
    command = expand_exec(app, terminal)
    if not command:
        return False
    cwd = app["cwd"] if app["cwd"] and os.path.isdir(app["cwd"]) else None
    try:
        subprocess.Popen(
            command,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        print(f"spotlight: failed to launch {app['name']}: {exc}", file=sys.stderr)
        return False
    save_history(app["id"])
    return True


# ── animation primitives ─────────────────────────────────────────────────────

class Tween:
    def __init__(self, on_update, value=0.0):
        self.on_update = on_update
        self.widget = None
        self.value = float(value)
        self.running = False
        self.tick_id = None
        self.started = 0.0
        self.start_value = self.value
        self.target = self.value
        self.duration = 1.0
        self.easing = ease_out_cubic

    def bind(self, widget):
        self.widget = widget
        return self

    def snap(self, value):
        self.stop()
        self.value = float(value)
        self.target = self.value
        self._apply()

    def to(self, target, duration_ms=180.0, easing=ease_out_cubic):
        target = float(target)
        if abs(target - self.value) < 0.001:
            self.stop()
            self.value = target
            self.target = target
            self._apply()
            return
        self.start_value = self.value
        self.target = target
        self.started = time.monotonic()
        self.duration = max(1.0, float(duration_ms))
        self.easing = easing
        if not self.running:
            self.running = True
            self.tick_id = self.widget.add_tick_callback(self._tick)

    def stop(self):
        if self.running and self.tick_id is not None and self.widget is not None:
            self.widget.remove_tick_callback(self.tick_id)
        self.running = False
        self.tick_id = None

    def _apply(self):
        self.on_update(self.value)

    def _tick(self, widget, frame_clock):
        raw = min(1.0, (time.monotonic() - self.started) * 1000.0 / self.duration)
        eased = self.easing(raw)
        self.value = self.start_value + (self.target - self.start_value) * eased
        self._apply()
        if raw >= 1.0:
            self.value = self.target
            self._apply()
            self.running = False
            self.tick_id = None
            return False
        return True


def rounded_rect(cr, x, y, width, height, radius):
    radius = min(radius, width / 2.0, height / 2.0)
    cr.new_sub_path()
    cr.arc(x + width - radius, y + radius, radius, -math.pi / 2.0, 0)
    cr.arc(x + width - radius, y + height - radius, radius, 0, math.pi / 2.0)
    cr.arc(x + radius, y + height - radius, radius, math.pi / 2.0, math.pi)
    cr.arc(x + radius, y + radius, radius, math.pi, 3.0 * math.pi / 2.0)
    cr.close_path()


class SelectionHighlight(Gtk.DrawingArea):
    def __init__(self, color):
        super().__init__()
        self.color = color
        self.visible_flag = False
        self.y = float(HL_INSET)
        self.tween = Tween(self._on_y, self.y).bind(self)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_draw_func(self.draw)

    def _on_y(self, value):
        self.y = value
        self.queue_draw()

    def set_visible_flag(self, flag):
        if flag != self.visible_flag:
            self.visible_flag = flag
            self.queue_draw()

    def set_y(self, y, animate=True):
        if animate:
            self.tween.to(y, 130.0, ease_out_cubic)
        else:
            self.tween.snap(y)

    def draw(self, area, cr, width, height):
        if not self.visible_flag or width <= 16:
            return
        y = self.y
        rect_h = ROW_H - 2 * HL_INSET
        if y + rect_h < 0 or y > height:
            return
        rounded_rect(cr, 8.0, y, max(1.0, width - 16.0), rect_h, 12.0)
        cr.set_source_rgba(*self.color)
        cr.fill()


class Magnifier(Gtk.DrawingArea):
    def __init__(self):
        super().__init__()
        self.set_content_width(22)
        self.set_content_height(22)
        self.set_valign(Gtk.Align.CENTER)
        self.set_draw_func(self.draw)

    def draw(self, area, cr, width, height):
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.72)
        cr.set_line_width(2.0)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.arc(9.5, 9.5, 6.0, 0, 2.0 * math.pi)
        cr.stroke()
        cr.move_to(14.0, 14.0)
        cr.line_to(19.0, 19.0)
        cr.stroke()


# ── launcher window ──────────────────────────────────────────────────────────

class SpotlightWindow(Gtk.ApplicationWindow):
    def __init__(self, app, cfg, apps):
        super().__init__(application=app, title="Spotlight")
        self.app = app
        self.cfg = cfg
        self.apps = apps
        self.history = load_history()
        self.matches = []
        self.rows = []
        self.selected = 0
        self.closing = False
        self.target_panel_h = 0
        self.offset = 0
        self.applied_panel_h = 0
        self.applied_total_h = -1
        self.selection_rgba = parse_rgba(cfg["selection"], DEFAULTS["selection"])

        self.set_decorated(False)
        self.set_resizable(False)
        self.add_css_class("spotlight-window")

        self.icon_theme = Gtk.IconTheme.new()
        if cfg["icon_theme"]:
            self.icon_theme.set_theme_name(cfg["icon_theme"])

        Gtk4LayerShell.init_for_window(self)
        Gtk4LayerShell.set_namespace(self, "launcher")
        Gtk4LayerShell.set_layer(self, Gtk4LayerShell.Layer.OVERLAY)
        Gtk4LayerShell.set_keyboard_mode(self, Gtk4LayerShell.KeyboardMode.EXCLUSIVE)
        Gtk4LayerShell.set_exclusive_zone(self, 0)
        Gtk4LayerShell.set_anchor(self, Gtk4LayerShell.Edge.TOP, True)
        Gtk4LayerShell.set_margin(self, Gtk4LayerShell.Edge.TOP, TOP_MARGIN)

        self.height_tween = Tween(self._apply_panel_height, 0.0).bind(self)
        self.opacity_tween = Tween(self._apply_opacity, 0.0).bind(self)
        self.margin_tween = Tween(self._apply_margin, TOP_MARGIN).bind(self)
        self.list_fade_tween = Tween(self._apply_list_opacity, 1.0).bind(self)

        self.build_ui()
        self.connect("close-request", self.on_close_request)
        self.refresh("", animate=False)

        # Collapse to the search pill before the opening animation.
        self.height_tween.snap(0.0)
        self.opacity_tween.snap(0.0)
        self.list_fade_tween.snap(1.0)
        self._apply_margin(TOP_MARGIN - 12.0)
        self.present()
        self.entry.grab_focus()
        self.play_open()

    # ── layout ───────────────────────────────────────────────────────────────

    def build_ui(self):
        self.card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.card.add_css_class("card")
        self.set_child(self.card)

        search = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        search.set_size_request(-1, SEARCH_H)
        search.set_margin_start(24)
        search.set_margin_end(18)
        search.append(Magnifier())

        self.entry = Gtk.Entry()
        self.entry.add_css_class("search-entry")
        self.entry.set_hexpand(True)
        self.entry.set_valign(Gtk.Align.CENTER)
        self.entry.set_placeholder_text("Spotlight Search")
        self.entry.connect("changed", self.on_query_changed)
        self.entry.connect("activate", self.on_entry_activate)
        search.append(self.entry)

        keycap = Gtk.Label(label="esc")
        keycap.add_css_class("keycap")
        keycap.set_valign(Gtk.Align.CENTER)
        search.append(keycap)
        self.card.append(search)

        # Animated viewport: min/max content height is driven by height_tween.
        self.panel_clip = Gtk.ScrolledWindow()
        self.panel_clip.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.EXTERNAL)
        self.panel_clip.set_min_content_height(0)
        self.panel_clip.set_max_content_height(0)
        self.panel_clip.set_hexpand(True)
        self.panel_clip.add_css_class("panel-clip")
        self.card.append(self.panel_clip)

        self.panel_content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.panel_clip.set_child(self.panel_content)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        header.set_size_request(-1, HEADER_H)
        header.set_margin_start(24)
        header.set_margin_end(24)
        self.section_label = Gtk.Label(label="SUGGESTED")
        self.section_label.add_css_class("section")
        self.section_label.set_xalign(0.0)
        self.section_label.set_valign(Gtk.Align.CENTER)
        if hasattr(Pango, "attr_letter_spacing_new"):
            attrs = Pango.AttrList()
            attrs.insert(Pango.attr_letter_spacing_new(1100))
            self.section_label.set_attributes(attrs)
        header.append(self.section_label)
        self.panel_content.append(header)

        self.results_overlay = Gtk.Overlay()
        self.results_overlay.set_size_request(-1, EMPTY_H)
        self.results_overlay.set_hexpand(True)
        self.highlight = SelectionHighlight(self.selection_rgba)
        self.results_overlay.set_child(self.highlight)

        self.listbox = self.build_listbox()
        self.listbox.set_hexpand(True)
        self.listbox.set_vexpand(True)
        self.results_overlay.add_overlay(self.listbox)
        self.results_overlay.set_measure_overlay(self.listbox, False)

        self.empty_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.empty_box.set_halign(Gtk.Align.CENTER)
        self.empty_box.set_valign(Gtk.Align.CENTER)
        self.empty_title = Gtk.Label(label="No results")
        self.empty_title.add_css_class("empty-title")
        self.empty_sub = Gtk.Label(label="Try an app name or keyword.")
        self.empty_sub.add_css_class("empty-sub")
        self.empty_box.append(self.empty_title)
        self.empty_box.append(self.empty_sub)
        self.results_overlay.add_overlay(self.empty_box)
        self.results_overlay.set_measure_overlay(self.empty_box, False)
        self.panel_content.append(self.results_overlay)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        footer.add_css_class("footer")
        footer.set_size_request(-1, FOOTER_H)
        footer.set_margin_start(24)
        footer.set_margin_end(24)
        left = Gtk.Label(label="↑↓  Navigate     ↵  Open")
        left.add_css_class("footer-hint")
        left.set_hexpand(True)
        left.set_xalign(0.0)
        left.set_valign(Gtk.Align.CENTER)
        right = Gtk.Label(label="esc  Close")
        right.add_css_class("footer-hint")
        right.set_xalign(1.0)
        right.set_valign(Gtk.Align.CENTER)
        footer.append(left)
        footer.append(right)
        self.panel_content.append(footer)

        controller = Gtk.EventControllerKey()
        controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        controller.connect("key-pressed", self.on_key_pressed)
        self.add_controller(controller)

        scroll = Gtk.EventControllerScroll()
        scroll.set_flags(Gtk.EventControllerScrollFlags.VERTICAL)
        scroll.connect("scroll", self.on_mouse_scroll)
        self.add_controller(scroll)

    def build_listbox(self):
        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        self.listbox.set_activate_on_single_click(True)
        self.listbox.connect("row-activated", self.on_row_activated)
        return self.listbox

    # ── animations ───────────────────────────────────────────────────────────

    def play_open(self):
        self.height_tween.to(self.target_panel_h, OPEN_MS, ease_out_expo)
        self.opacity_tween.to(1.0, 220.0, ease_out_cubic)
        self.margin_tween.to(float(TOP_MARGIN), 300.0, ease_out_cubic)

    def close_animated(self):
        if self.closing:
            return
        self.closing = True
        self.height_tween.to(0.0, CLOSE_MS, ease_in_cubic)
        self.opacity_tween.to(0.0, CLOSE_MS - 20.0, ease_in_cubic)
        self.margin_tween.to(float(TOP_MARGIN - 8), CLOSE_MS - 10.0, ease_in_cubic)
        GLib.timeout_add(CLOSE_MS + 12, self.finish_close)

    def finish_close(self):
        if self.get_visible():
            self.destroy()
        self.app.quit()
        return False

    def _apply_panel_height(self, value):
        h = max(0, int(round(value)))
        if h != self.applied_panel_h:
            if h > self.applied_panel_h:
                self.panel_clip.set_max_content_height(h)
                self.panel_clip.set_min_content_height(h)
            else:
                self.panel_clip.set_min_content_height(h)
                self.panel_clip.set_max_content_height(h)
            self.applied_panel_h = h
        total = SEARCH_H + h
        if total != self.applied_total_h:
            self.applied_total_h = total
            self.set_default_size(WIDTH, total)
            self.set_size_request(WIDTH, total)

    def _apply_opacity(self, value):
        self.card.set_opacity(max(0.0, min(1.0, value)))

    def _apply_margin(self, value):
        Gtk4LayerShell.set_margin(self, Gtk4LayerShell.Edge.TOP, max(0, int(round(value))))

    def _apply_list_opacity(self, value):
        self.results_overlay.set_opacity(max(0.0, min(1.0, value)))

    # ── data ─────────────────────────────────────────────────────────────────

    def on_query_changed(self, entry):
        self.refresh(entry.get_text(), animate=True)

    def refresh(self, query, animate=True):
        self.matches = ranked_apps(self.apps, query, self.history)
        self.offset = 0
        self.selected = 0
        self.render_rows()

        empty = not self.matches
        self.empty_box.set_visible(empty)
        self.listbox.set_visible(not empty)
        self.highlight.set_visible_flag(not empty)
        self.highlight.set_y(float(HL_INSET), animate=False)

        area_h = EMPTY_H if empty else min(len(self.matches), MAX_ROWS) * ROW_H
        self.results_overlay.set_size_request(-1, area_h)
        self.target_panel_h = HEADER_H + area_h + FOOTER_H
        self.section_label.set_label("SUGGESTED" if not query.strip() else "APPLICATIONS")
        if empty:
            cleaned = query.strip()
            self.empty_title.set_label(f"No results for “{cleaned}”")
            self.empty_sub.set_label("Try an app name or keyword.")

        if animate:
            self.height_tween.to(float(self.target_panel_h), 170.0, ease_out_cubic)
            self.list_fade_tween.snap(0.45)
            self.list_fade_tween.to(1.0, 110.0, ease_out_cubic)
        else:
            self.height_tween.snap(float(self.target_panel_h))
            self.list_fade_tween.snap(1.0)

    def render_rows(self):
        self.listbox.remove_all()
        self.rows = []
        for visible_index, app in enumerate(self.matches[self.offset:self.offset + MAX_ROWS]):
            index = self.offset + visible_index
            row = self.make_row(app, index)
            if index == self.selected:
                row.add_css_class("selected")
            self.listbox.append(row)
            self.rows.append(row)

    def make_row(self, app, index):
        row = Gtk.ListBoxRow()
        row.app_entry = app
        row.index = index
        row.set_activatable(True)
        row.set_size_request(-1, ROW_H)
        row.add_css_class("app-row")
        if hasattr(row, "set_cursor_from_name"):
            row.set_cursor_from_name("pointer")

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        box.set_margin_start(12)
        box.set_margin_end(12)
        icon = self.make_icon(app["icon"])
        if icon is not None:
            box.append(icon)

        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        texts.set_valign(Gtk.Align.CENTER)
        texts.set_hexpand(True)
        name = Gtk.Label(label=app["name"])
        name.add_css_class("row-name")
        name.set_xalign(0.0)
        name.set_ellipsize(Pango.EllipsizeMode.END)
        subtitle_text = app["generic"] or app["comment"] or "Application"
        subtitle_text = subtitle_text.rstrip(".")
        sub = Gtk.Label(label=subtitle_text)
        sub.add_css_class("row-sub")
        sub.set_xalign(0.0)
        sub.set_ellipsize(Pango.EllipsizeMode.END)
        texts.append(name)
        texts.append(sub)
        box.append(texts)
        row.set_child(box)

        motion = Gtk.EventControllerMotion()
        motion.connect("enter", lambda *_args: self.on_row_hover(index))
        row.add_controller(motion)
        return row

    def make_icon(self, icon_name):
        if not icon_name:
            icon_name = "application-x-executable"
        image = None
        if os.path.isabs(icon_name) and os.path.exists(icon_name):
            try:
                image = Gtk.Image.new_from_file(icon_name)
            except Exception:
                image = None
        else:
            paintable = None
            for candidate in (icon_name, "application-x-executable"):
                try:
                    paintable = self.icon_theme.lookup_icon(
                        candidate, None, ICON_SIZE, 1, Gtk.TextDirection.NONE, 0
                    )
                except Exception:
                    paintable = None
                if paintable is not None:
                    break
            if paintable is not None:
                image = Gtk.Image.new_from_paintable(paintable)
        if image is None:
            return None
        image.set_pixel_size(ICON_SIZE)
        image.set_valign(Gtk.Align.CENTER)
        return image

    # ── selection ────────────────────────────────────────────────────────────

    def on_row_hover(self, index):
        if self.closing or index == self.selected:
            return
        self.select_index(index, scroll=False)

    def select_index(self, index, scroll=True):
        if not self.matches:
            return
        index = max(0, min(index, len(self.matches) - 1))
        old_offset = self.offset
        if index < self.offset:
            self.offset = index
        elif index >= self.offset + MAX_ROWS:
            self.offset = index - MAX_ROWS + 1
        max_offset = max(0, len(self.matches) - MAX_ROWS)
        self.offset = max(0, min(self.offset, max_offset))
        self.selected = index
        if self.offset != old_offset or not self.rows:
            self.render_rows()
        else:
            for visible_index, row in enumerate(self.rows):
                if visible_index + self.offset == index:
                    row.add_css_class("selected")
                else:
                    row.remove_css_class("selected")
        self.update_highlight(animate=(self.offset == old_offset))

    def update_highlight(self, animate=True):
        if not self.matches or not self.rows:
            self.highlight.set_visible_flag(False)
            return
        visible_index = self.selected - self.offset
        visible_index = max(0, min(visible_index, len(self.rows) - 1))
        y = visible_index * ROW_H + HL_INSET
        self.highlight.set_visible_flag(True)
        self.highlight.set_y(y, animate=animate)

    def move_selection(self, delta):
        if not self.matches:
            return
        self.select_index((self.selected + delta) % len(self.matches))

    # ── input ────────────────────────────────────────────────────────────────

    def on_key_pressed(self, controller, keyval, keycode, state):
        if self.closing:
            return True
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        if keyval == Gdk.KEY_Escape:
            self.close_animated()
            return True
        if keyval in (Gdk.KEY_Down, Gdk.KEY_KP_Down) or (ctrl and keyval == Gdk.KEY_n):
            self.move_selection(1)
            return True
        if keyval in (Gdk.KEY_Up, Gdk.KEY_KP_Up) or (ctrl and keyval == Gdk.KEY_p):
            self.move_selection(-1)
            return True
        if keyval == Gdk.KEY_Page_Down:
            self.move_selection(MAX_ROWS)
            return True
        if keyval == Gdk.KEY_Page_Up:
            self.move_selection(-MAX_ROWS)
            return True
        if keyval == Gdk.KEY_Home:
            self.select_index(0)
            return True
        if keyval == Gdk.KEY_End:
            self.select_index(len(self.rows) - 1)
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self.activate_selected()
            return True
        return False

    def on_mouse_scroll(self, controller, dx, dy):
        if not self.matches or len(self.matches) <= MAX_ROWS:
            return False
        step = 1 if dy > 0 else -1
        max_offset = len(self.matches) - MAX_ROWS
        new_offset = max(0, min(max_offset, self.offset + step))
        if new_offset == self.offset:
            return True
        self.offset = new_offset
        if self.selected < self.offset:
            self.selected = self.offset
        elif self.selected >= self.offset + MAX_ROWS:
            self.selected = self.offset + MAX_ROWS - 1
        self.render_rows()
        self.update_highlight(animate=False)
        return True

    def on_entry_activate(self, _entry):
        self.activate_selected()

    def activate_selected(self):
        if self.closing or not self.rows:
            return
        row = self.rows[self.selected]
        app = getattr(row, "app_entry", None)
        if app is None:
            return
        if launch_app(app, self.cfg["terminal"]):
            self.close_animated()

    def on_row_activated(self, _listbox, row):
        if self.closing:
            return
        app = getattr(row, "app_entry", None)
        if app is not None and launch_app(app, self.cfg["terminal"]):
            self.close_animated()

    def on_close_request(self, _window):
        if not self.closing:
            self.close_animated()
            return True
        return False


class SpotlightApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="com.duckshell.Spotlight", flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.cfg = None
        self.apps = None
        self.window = None

    def do_activate(self):
        if self.window is not None:
            self.window.present()
            self.window.entry.grab_focus()
            return
        if self.cfg is None:
            self.cfg = load_config()
            self.apps = load_apps()
            provider = Gtk.CssProvider()
            provider.load_from_string(build_css(self.cfg))
            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_USER + 1
            )
        self.window = SpotlightWindow(self, self.cfg, self.apps)
        self.window.connect("destroy", self.on_destroy)

    def on_destroy(self, _window):
        self.window = None


def main():
    GLib.set_prgname("spotlight")
    GLib.set_application_name("Spotlight")
    return SpotlightApp().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
