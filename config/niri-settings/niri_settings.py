#!/usr/bin/env python3
"""duckshell — Niri Settings GUI.

Pages: Wallpaper, User, Desktop, Idle & Lock, Notifications, Terminal & Launcher,
Crosshair, Dynamic monitors, Network, Bluetooth, Performance, System, Apps,
Startup Apps, Email and Local AI.
Inspired by ML4W / Caelestia / end-4 settings panels.
"""
import cairo
import configparser
import glob
import json
import math
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import threading
import urllib.request

os.environ.setdefault("GDK_BACKEND", "wayland")

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")

from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk
try:
    gi.require_version("GioUnix", "2.0")
    from gi.repository import GioUnix
except Exception:
    GioUnix = None

HOME = os.path.expanduser("~")
sys.path.insert(0, os.path.join(HOME, ".config/niri-anim"))
from anim import (  # noqa: E402
    animate,
    delayed,
    fade_in,
    fade_out,
    ease_in_cubic,
    ease_out_cubic,
    ease_out_quint,
)
CROSSHAIR_DIR = os.path.join(HOME, ".config/niri-crosshair")
sys.path.insert(0, CROSSHAIR_DIR)
import crosshair_common as xhair  # noqa: E402
CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")),
    "niri-settings",
)
STYLE_PATH = os.path.join(CONFIG_DIR, "style.css")
THUMB_DIR = os.path.join(CONFIG_DIR, "thumbs")
LIB_DIR = os.path.join(HOME, ".config/niri/wallpapers/library")
CURRENT_MAIN = os.path.join(HOME, ".config/niri/.current-wallpaper-main")
USER_JSON = os.path.join(HOME, ".config/power-menu/user.json")
AVATAR_PATH = os.path.join(HOME, ".config/power-menu/avatar.png")
MONITORS_JSON = os.path.join(HOME, ".config/niri/monitors.json")
AI_CONFIG = os.path.join(HOME, ".config/niri-ai/config.json")
PREFS_JSON = os.path.join(CONFIG_DIR, "preferences.json")
NIRI_CONFIG = os.path.join(HOME, ".config/niri/config.kdl")
SWAYIDLE_CONFIG = os.path.join(HOME, ".config/swayidle/config")
LOCK_CONFIG = os.path.join(HOME, ".config/niri-lock/config.json")
SWAYNC_CONFIG = os.path.join(HOME, ".config/swaync/config.json")
KITTY_CONFIG = os.path.join(HOME, ".config/kitty/kitty.conf")
FUZZEL_CONFIG = os.path.join(HOME, ".config/fuzzel/fuzzel.ini")
EMAIL_CONFIG = os.path.join(CONFIG_DIR, "email.json")
AUTOSTART_DIRS = [
    os.path.join(HOME, ".config/autostart"),
    "/etc/xdg/autostart",
]
APPLICATION_DIRS = [
    os.path.join(HOME, ".local/share/applications"),
    "/usr/share/applications",
    "/var/lib/flatpak/exports/share/applications",
    os.path.join(HOME, ".local/share/flatpak/exports/share/applications"),
]
DEFAULT_APP_TYPES = [
    ("Web browser", "x-scheme-handler/http"),
    ("File manager", "inode/directory"),
    ("Text editor", "text/plain"),
    ("PDF viewer", "application/pdf"),
    ("Image viewer", "image/png"),
    ("Video player", "video/mp4"),
    ("Audio player", "audio/mpeg"),
]

# ── tiny config text helpers (Niri KDL / Kitty / Fuzzel / Swaylock) ────────
ANIM_PROFILES = {
    "smooth": {"open": 420, "close": 300, "shot": 320, "damping": "0.88", "stiffness": 420},
    "balanced": {"open": 360, "close": 240, "shot": 260, "damping": "0.90", "stiffness": 520},
    "snappy": {"open": 230, "close": 150, "shot": 180, "damping": "0.97", "stiffness": 820},
}


def find_brace_end(text, open_pos):
    depth = 0
    i = open_pos
    n = len(text)
    in_string = False
    quote = ""
    line_comment = False
    while i < n:
        ch = text[i]
        if line_comment:
            if ch == "\n":
                line_comment = False
        elif in_string:
            if ch == "\\":
                i += 1
            elif ch == quote:
                in_string = False
        else:
            if ch == "/" and i + 1 < n and text[i + 1] == "/":
                line_comment = True
                i += 1
            elif ch == '"':
                in_string = True
                quote = ch
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return i
        i += 1
    return -1


def block_spans(text, header, predicate=None):
    spans = []
    pattern = re.compile(r"(?m)^([ \t]*)" + re.escape(header) + r"[ \t]*\{")
    for match in pattern.finditer(text):
        open_pos = text.find("{", match.start())
        close_pos = find_brace_end(text, open_pos)
        if close_pos < 0:
            continue
        body = text[open_pos + 1 : close_pos]
        if predicate is None or predicate(body):
            spans.append((open_pos + 1, close_pos))
    return spans


def edit_block(text, header, editor, predicate=None, occurrence=0):
    spans = block_spans(text, header, predicate)
    if len(spans) <= occurrence:
        return text
    start, end = spans[occurrence]
    new_body = editor(text[start:end])
    return text[:start] + new_body + text[end:]


def block_line(body, key, default=None):
    match = re.search(r"(?m)^[ \t]*" + re.escape(key) + r"(?:[ \t]+([^\n]+?))?[ \t]*$", body)
    if not match:
        return default
    return (match.group(1) or "").strip()


def block_has_flag(body, key):
    return bool(re.search(r"(?m)^[ \t]*" + re.escape(key) + r"\b[^\n]*$", body))


def insert_block_item(body, item, indent="    "):
    """Insert a new indented line while preserving the closing-brace indent."""
    match = re.search(r"\n([ \t]*)$", body)
    if match:
        core = body[: match.start()]
        tail = match.group(0)
    else:
        core = body.rstrip(" \t\n")
        tail = ""
    if not core.strip():
        return f"\n{indent}{item}\n"
    return core + f"\n{indent}{item}" + (tail if tail else "\n")


def set_block_line(body, key, value, indent="    "):
    pattern = re.compile(r"(?m)^([ \t]*)" + re.escape(key) + r"\b[^\n]*$")
    match = pattern.search(body)
    if match:
        return pattern.sub(lambda m: f"{m.group(1)}{key} {value}", body, count=1)
    return insert_block_item(body, f"{key} {value}", indent)


def set_block_flag(body, key, enabled, indent="    "):
    pattern = re.compile(r"(?m)^([ \t]*)" + re.escape(key) + r"\b[^\n]*(?:\n|$)")
    if enabled:
        if pattern.search(body):
            return body
        return insert_block_item(body, key, indent)
    return pattern.sub("", body)


def set_plain_line(text, key, value, sep=" "):
    pattern = re.compile(r"(?m)^([ \t]*)" + re.escape(key) + r"(?:[ \t]+|=).*$")
    if pattern.search(text):
        return pattern.sub(lambda m: f"{m.group(1)}{key}{sep}{value}", text, count=1)
    stripped = text.rstrip("\n")
    sep_nl = "\n" if stripped else ""
    return stripped + sep_nl + f"{key}{sep}{value}\n"


def get_ini_value(text, key, default=None):
    match = re.search(r"(?m)^[ \t]*" + re.escape(key) + r"[ \t]*=[ \t]*([^\n#]*)", text)
    return match.group(1).strip() if match else default


def set_ini_value(text, key, value):
    pattern = re.compile(r"(?m)^[ \t]*" + re.escape(key) + r"[ \t]*=.*$")
    if pattern.search(text):
        return pattern.sub(lambda _m: f"{key}={value}", text, count=1)
    stripped = text.rstrip("\n")
    sep = "\n" if stripped else ""
    return stripped + sep + f"{key}={value}\n"


def animation_profile_from_text(text):
    match = re.search(r"window-open\s*\{[^}]*duration-ms[ \t]+(\d+)", text, re.S)
    if not match:
        return "balanced"
    duration = int(match.group(1))
    if duration <= 300:
        return "snappy"
    if duration >= 400:
        return "smooth"
    return "balanced"


ANIM_SPRINGS = {
    "workspace-switch": ("0.90", 500, "0.0001"),
    "horizontal-view-movement": ("0.90", 520, "0.0001"),
    "window-movement": ("0.90", 620, "0.0001"),
    "window-resize": ("0.90", 620, "0.0001"),
    "config-notification-open-close": ("0.72", 700, "0.001"),
    "exit-confirmation-open-close": ("0.78", 520, "0.01"),
    "overview-open-close": ("0.90", 520, "0.0001"),
    "recent-windows-close": ("0.90", 650, "0.001"),
}


def apply_animation_profile_text(text, profile):
    profile = profile if profile in ANIM_PROFILES else "balanced"
    spec = ANIM_PROFILES[profile]

    def spring_for(damping, stiffness, epsilon):
        if profile == "balanced":
            return damping, stiffness, epsilon
        if profile == "smooth":
            return f"{min(0.95, float(damping) + 0.04):.2f}", max(200, round(stiffness * 0.82)), epsilon
        return f"{min(0.98, float(damping) + 0.08):.2f}", round(stiffness * 1.45), epsilon

    def edit_anim(body):
        for name, key in (
            ("window-open", "open"),
            ("window-close", "close"),
            ("screenshot-ui-open", "shot"),
        ):
            def edit_one(chunk, dur=spec[key]):
                return re.sub(
                    r"(?m)^([ \t]*)duration-ms[ \t]+\d+",
                    lambda m: f"{m.group(1)}duration-ms {dur}",
                    chunk,
                )
            body = edit_block(body, name, edit_one)
        for name, (damping, stiffness, epsilon) in ANIM_SPRINGS.items():
            nd, ns, ne = spring_for(damping, stiffness, epsilon)
            def edit_spring(chunk, nd=nd, ns=ns, ne=ne):
                return re.sub(
                    r"(?m)^([ \t]*)spring damping-ratio=[\d.]+ stiffness=\d+ epsilon=[\d.]+",
                    lambda m: f"{m.group(1)}spring damping-ratio={nd} stiffness={ns} epsilon={ne}",
                    chunk,
                )
            body = edit_block(body, name, edit_spring)
        return body

    return edit_block(text, "animations", edit_anim)


def load_niri_values(text):
    values = {
        "gaps": 10,
        "border_width": 2,
        "corner_radius": 16,
        "window_opacity": 0.94,
        "active_opacity": 0.98,
        "inactive_opacity": 0.90,
        "shadow_on": True,
        "shadow_softness": 38,
        "blur_passes": 4,
        "blur_noise": 0.02,
        "overview_zoom": 0.35,
        "cursor_size": 24,
        "cursor_autohide": True,
        "cursor_hide_ms": 8000,
        "repeat_delay": 250,
        "repeat_rate": 35,
        "layout": "us",
        "tap": True,
        "natural_scroll": True,
        "dwt": True,
        "left_handed": False,
        "accel_speed": 0.0,
        "focus_follows_mouse": True,
        "anim_profile": animation_profile_from_text(text),
    }
    parsed = False

    def parse_input(body):
        nonlocal parsed
        parsed = True
        xkb_spans = block_spans(body, "xkb")
        if xkb_spans:
            xb = body[xkb_spans[0][0]:xkb_spans[0][1]]
            layout = block_line(xb, "layout")
            if layout:
                values["layout"] = layout.strip('"')
        for key, out_key in (("repeat-delay", "repeat_delay"), ("repeat-rate", "repeat_rate")):
            raw = block_line(body, key)
            if raw:
                try:
                    values[out_key] = int(float(raw))
                except ValueError:
                    pass
        tp_spans = block_spans(body, "touchpad")
        if tp_spans:
            tb = body[tp_spans[0][0]:tp_spans[0][1]]
            values["tap"] = block_has_flag(tb, "tap")
            values["natural_scroll"] = block_has_flag(tb, "natural-scroll")
            values["dwt"] = block_has_flag(tb, "dwt")
            values["left_handed"] = block_has_flag(tb, "left-handed")
            raw = block_line(tb, "accel-speed")
            if raw:
                try:
                    values["accel_speed"] = float(raw)
                except ValueError:
                    pass
        values["focus_follows_mouse"] = bool(re.search(r"(?m)^[ \t]*focus-follows-mouse\b", body))
        return body

    edit_block(text, "input", parse_input)

    def parse_layout(body):
        raw = block_line(body, "gaps")
        if raw:
            try: values["gaps"] = int(float(raw))
            except ValueError: pass
        for header, callback in (
            ("border", lambda b: values.__setitem__("border_width", int(float(block_line(b, "width", "2"))))),
        ):
            spans = block_spans(body, header)
            if spans:
                try: callback(body[spans[0][0]:spans[0][1]])
                except ValueError: pass
        spans = block_spans(body, "shadow")
        if spans:
            sb = body[spans[0][0]:spans[0][1]]
            values["shadow_on"] = not block_has_flag(sb, "off")
            raw = block_line(sb, "softness")
            if raw:
                try: values["shadow_softness"] = int(float(raw))
                except ValueError: pass
        return body

    edit_block(text, "layout", parse_layout)

    def parse_blur(body):
        for key, out_key, caster in (("passes", "blur_passes", int), ("noise", "blur_noise", float)):
            raw = block_line(body, key)
            if raw:
                try: values[out_key] = caster(float(raw))
                except ValueError: pass
        return body

    edit_block(text, "blur", parse_blur)

    def parse_overview(body):
        raw = block_line(body, "zoom")
        if raw:
            try: values["overview_zoom"] = float(raw)
            except ValueError: pass
        return body

    edit_block(text, "overview", parse_overview)

    def parse_cursor(body):
        raw = block_line(body, "xcursor-size")
        if raw:
            try: values["cursor_size"] = int(float(raw))
            except ValueError: pass
        raw = block_line(body, "hide-after-inactive-ms")
        values["cursor_autohide"] = raw is not None
        if raw:
            try: values["cursor_hide_ms"] = int(float(raw))
            except ValueError: pass
        return body

    edit_block(text, "cursor", parse_cursor)

    # window-rule blocks are top-level; scan directly
    for predicate, keys in (
        (lambda x: "geometry-corner-radius" in x and "match " not in x, [("geometry-corner-radius", "corner_radius"), ("opacity", "window_opacity")]),
        (lambda x: "match is-active=true" in x, [("opacity", "active_opacity")]),
        (lambda x: "match is-active=false" in x, [("opacity", "inactive_opacity")]),
    ):
        spans = block_spans(text, "window-rule", predicate)
        if spans:
            wb = text[spans[0][0]:spans[0][1]]
            for key, out_key in keys:
                raw = block_line(wb, key)
                if raw:
                    try: values[out_key] = float(raw) if out_key.endswith("opacity") else int(float(raw))
                    except ValueError: pass
    return values


def apply_niri_values(text, values):
    def edit_input(body):
        def edit_xkb(xb):
            return set_block_line(xb, "layout", f'"{values["layout"]}"', "            ")
        body = edit_block(body, "xkb", edit_xkb)
        body = set_block_line(body, "repeat-delay", values["repeat_delay"], "        ")
        body = set_block_line(body, "repeat-rate", values["repeat_rate"], "        ")
        def edit_touchpad(tb):
            tb = set_block_flag(tb, "tap", values["tap"], "        ")
            tb = set_block_flag(tb, "natural-scroll", values["natural_scroll"], "        ")
            tb = set_block_flag(tb, "dwt", values["dwt"], "        ")
            tb = set_block_flag(tb, "left-handed", values["left_handed"], "        ")
            tb = set_block_line(tb, "accel-speed", f"{values['accel_speed']:.2f}", "        ")
            return tb
        body = edit_block(body, "touchpad", edit_touchpad)
        body = set_block_flag(body, "focus-follows-mouse", False)
        if values["focus_follows_mouse"]:
            body = insert_block_item(body, 'focus-follows-mouse max-scroll-amount="0%"', "    ")
        return body

    text = edit_block(text, "input", edit_input)

    def edit_layout(body):
        body = set_block_line(body, "gaps", values["gaps"], "    ")
        body = edit_block(body, "border", lambda b: set_block_line(b, "width", values["border_width"], "        "))
        def edit_shadow(sb):
            sb = re.sub(r"(?m)^([ \t]*)(on|off)\b", lambda m: f"{m.group(1)}{'on' if values['shadow_on'] else 'off'}", sb, count=1)
            sb = set_block_line(sb, "softness", values["shadow_softness"], "        ")
            return sb
        body = edit_block(body, "shadow", edit_shadow)
        return body

    text = edit_block(text, "layout", edit_layout)
    text = edit_block(text, "blur", lambda b: set_block_line(set_block_line(b, "passes", values["blur_passes"], "    "), "noise", f"{values['blur_noise']:g}", "    "))
    text = edit_block(text, "overview", lambda b: set_block_line(b, "zoom", f"{values['overview_zoom']:.2f}", "    "))

    def edit_cursor(cb):
        cb = set_block_line(cb, "xcursor-size", values["cursor_size"], "    ")
        if values["cursor_autohide"]:
            cb = set_block_line(cb, "hide-after-inactive-ms", values["cursor_hide_ms"], "    ")
        else:
            cb = re.sub(r"(?m)^[ \t]*hide-after-inactive-ms[^\n]*\n?", "", cb)
        return cb

    text = edit_block(text, "cursor", edit_cursor)
    text = edit_block(
        text, "window-rule",
        lambda b: set_block_line(set_block_line(b, "geometry-corner-radius", values["corner_radius"], "    "), "opacity", f"{values['window_opacity']:.2f}", "    "),
        predicate=lambda b: "geometry-corner-radius" in b and "match " not in b,
    )
    text = edit_block(text, "window-rule", lambda b: set_block_line(b, "opacity", f"{values['active_opacity']:.2f}", "    "), predicate=lambda b: "match is-active=true" in b)
    text = edit_block(text, "window-rule", lambda b: set_block_line(b, "opacity", f"{values['inactive_opacity']:.2f}", "    "), predicate=lambda b: "match is-active=false" in b)
    return apply_animation_profile_text(text, values["anim_profile"])


def read_structure_values():
    try:
        with open(SWAYIDLE_CONFIG) as handle:
            idle_text = handle.read()
    except OSError:
        idle_text = ""
    try:
        with open(LOCK_CONFIG) as handle:
            lock_cfg = json.load(handle)
        if not isinstance(lock_cfg, dict):
            lock_cfg = {}
    except Exception:
        lock_cfg = {}

    def timeout_for(pattern):
        match = re.search(r"(?m)^timeout[ \t]+(\d+)[ \t]+.*" + pattern, idle_text)
        return int(match.group(1)) if match else 0

    return {
        "lock_timeout": timeout_for("(?:niri-lock|swaylock)"),
        "dpms_timeout": timeout_for("power-off-monitors"),
        "lock_before_sleep": bool(re.search(r"(?m)^before-sleep\b", idle_text)),
        "wake_monitors": bool(re.search(r"(?m)^after-resume\b", idle_text)),
        "lock_24h": bool(lock_cfg.get("clock_24h", True)),
        "lock_seconds": bool(lock_cfg.get("show_seconds", False)),
        "show_failed": bool(lock_cfg.get("show_failed", True)),
        "lock_dim": int(round(float(lock_cfg.get("dim", 0.2)) * 100)),
    }


def apply_structure_values(values):
    lock_cmd = "/home/tuff/.local/bin/niri-lock"
    timeouts = []
    if values["lock_timeout"] > 0:
        timeouts.append((values["lock_timeout"], f"'{lock_cmd}'"))
    if values["dpms_timeout"] > 0:
        timeouts.append((values["dpms_timeout"], "'/usr/sbin/niri msg action power-off-monitors'"))
    timeouts.sort(key=lambda item: item[0])
    lines = ["# Managed by Niri Settings (Idle & Lock)"]
    for seconds, command in timeouts:
        lines.append(f"timeout {seconds} {command}")
    if values["lock_before_sleep"]:
        lines.append(f"before-sleep '{lock_cmd}'")
    if values["wake_monitors"]:
        lines.append("after-resume '/usr/sbin/niri msg action power-on-monitors'")
    with open(SWAYIDLE_CONFIG, "w") as handle:
        handle.write("\n".join(lines) + "\n")

    ensure_dir(os.path.dirname(LOCK_CONFIG))
    write_json(
        LOCK_CONFIG,
        {
            "clock_24h": bool(values["lock_24h"]),
            "show_seconds": bool(values["lock_seconds"]),
            "show_failed": bool(values["show_failed"]),
            "dim": round(max(0, min(80, int(values["lock_dim"]))) / 100.0, 2),
        },
    )


def read_launch_values():
    try:
        kitty_text = open(KITTY_CONFIG).read()
    except OSError:
        kitty_text = ""
    try:
        fuzzel_text = open(FUZZEL_CONFIG).read()
    except OSError:
        fuzzel_text = ""

    def kitty_val(key, default, caster=str):
        match = re.search(r"(?m)^[ \t]*" + re.escape(key) + r"[ \t]+([^\n#]+)", kitty_text)
        if not match:
            return default
        try:
            return caster(match.group(1).strip())
        except Exception:
            return default

    def fuzzel_int(key, default):
        raw = get_ini_value(fuzzel_text, key)
        try:
            return int(raw)
        except (TypeError, ValueError):
            return default

    font_raw = get_ini_value(fuzzel_text, "font", "Iosevka Nerd Font:size=12")
    font_match = re.search(r"size=([\d.]+)", font_raw or "")
    return {
        "kitty_font_size": kitty_val("font_size", 12.0, float),
        "kitty_opacity": kitty_val("background_opacity", 0.80, float),
        "kitty_padding": kitty_val("window_padding_width", 18, int),
        "kitty_cursor_trail": kitty_val("cursor_trail", 6, int),
        "kitty_cursor_shape": kitty_val("cursor_shape", "beam"),
        "kitty_blur": kitty_val("background_blur", 0, int),
        "fuzzel_width": fuzzel_int("width", 44),
        "fuzzel_lines": fuzzel_int("lines", 10),
        "fuzzel_font_size": int(float(font_match.group(1))) if font_match else 12,
    }


def apply_launch_values(values):
    try:
        kitty_text = open(KITTY_CONFIG).read()
    except OSError:
        kitty_text = ""
    for key, val in (
        ("font_size", f"{values['kitty_font_size']:.1f}"),
        ("background_opacity", f"{values['kitty_opacity']:.2f}"),
        ("window_padding_width", values["kitty_padding"]),
        ("cursor_trail", values["kitty_cursor_trail"]),
        ("cursor_shape", values["kitty_cursor_shape"]),
        ("background_blur", values["kitty_blur"]),
    ):
        kitty_text = set_plain_line(kitty_text, key, val)
    with open(KITTY_CONFIG, "w") as handle:
        handle.write(kitty_text)

    try:
        fuzzel_text = open(FUZZEL_CONFIG).read()
    except OSError:
        fuzzel_text = ""
    fuzzel_text = set_ini_value(fuzzel_text, "width", values["fuzzel_width"])
    fuzzel_text = set_ini_value(fuzzel_text, "lines", values["fuzzel_lines"])
    font_raw = get_ini_value(fuzzel_text, "font", "Iosevka Nerd Font:size=12") or "Iosevka Nerd Font:size=12"
    if re.search(r"size=[\d.]+", font_raw):
        new_font = re.sub(r"size=[\d.]+", f"size={values['fuzzel_font_size']}", font_raw)
    else:
        new_font = f"{font_raw}:size={values['fuzzel_font_size']}"
    fuzzel_text = set_ini_value(fuzzel_text, "font", new_font)
    with open(FUZZEL_CONFIG, "w") as handle:
        handle.write(fuzzel_text)

WALLPAPER_NAMES = {
    "aurora-swan": "Aurora Swan",
    "nordic-mountain": "Nordic Mountain",
    "nordic-peaks": "Nordic Peaks",
    "swan-noir": "Swan Noir",
}
WALLPAPER_SUBS = {
    "aurora-swan": "Dual display · live palette",
    "nordic-mountain": "Monochrome · 5472×2976",
    "nordic-peaks": "Monochrome · 1920×1080",
    "swan-noir": "Monochrome · original swan",
}

AI_DEFAULTS = {
    "endpoint": "http://127.0.0.1:11434",
    "model": "bonsai-2:27b",
    "whisper_model": os.path.join(HOME, ".local/share/whisper/ggml-base.en.bin"),
    "temperature": 0.2,
    "max_tool_rounds": 6,
    "voice_auto_send": True,
}


def run(args, timeout=20, check=False):
    return subprocess.run(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout,
        check=check,
    )


def ensure_dir(path):
    os.makedirs(path, exist_ok=True)


def load_json(path, default):
    try:
        with open(path) as handle:
            return json.load(handle)
    except Exception:
        return dict(default)


def write_json(path, data):
    ensure_dir(os.path.dirname(path))
    with open(path, "w") as handle:
        json.dump(data, handle, indent=2)


def git_user_name():
    try:
        name = run(["git", "config", "--global", "user.name"], timeout=5).stdout.strip()
        if name:
            return name
    except Exception:
        pass
    return os.environ.get("USER", "User").capitalize()


def scan_wallpapers():
    ensure_dir(THUMB_DIR)
    ensure_dir(LIB_DIR)
    entries = []
    if not os.path.isdir(LIB_DIR):
        return entries
    files = sorted(os.listdir(LIB_DIR))
    grouped = {}
    for filename in files:
        stem, ext = os.path.splitext(filename)
        if ext.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
            continue
        if stem.endswith("-main"):
            grouped[stem[:-5]] = {"main": os.path.join(LIB_DIR, filename)}
        elif stem.endswith("-side"):
            continue
        else:
            grouped[stem] = {"main": os.path.join(LIB_DIR, filename)}
    for ident in sorted(grouped):
        main = grouped[ident]["main"]
        base_dir = os.path.dirname(main)
        side = None
        for ext in (".png", ".jpg", ".jpeg", ".webp"):
            candidate = os.path.join(base_dir, ident + "-side" + ext)
            if os.path.isfile(candidate):
                side = candidate
                break
        dual = side is not None
        if not side:
            side = main
        thumb = os.path.join(THUMB_DIR, ident + ".png")
        if not os.path.isfile(thumb):
            make_thumb(main, thumb)
        entries.append(
            {
                "id": ident,
                "name": WALLPAPER_NAMES.get(ident, ident.replace("-", " ").title()),
                "sub": WALLPAPER_SUBS.get(ident, "Monochrome" if not dual else "Dual display"),
                "main": main,
                "side": side,
                "thumb": thumb,
                "dual": dual,
            }
        )
    return entries


def make_thumb(source, target):
    try:
        if shutil.which("gm"):
            run(
                [
                    "gm",
                    "convert",
                    source,
                    "-auto-orient",
                    "-resize",
                    "620x348^",
                    "-gravity",
                    "center",
                    "-extent",
                    "620x348",
                    target,
                ],
                timeout=30,
            )
        elif shutil.which("ffmpeg"):
            run(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-i",
                    source,
                    "-vf",
                    "scale=620:348:force_original_aspect_ratio=increase,crop=620:348",
                    "-frames:v",
                    "1",
                    target,
                ],
                timeout=30,
            )
    except Exception:
        pass


def current_main_wallpaper():
    try:
        with open(CURRENT_MAIN) as handle:
            return os.path.realpath(handle.read().strip())
    except Exception:
        return ""


def default_avatar_path():
    candidates = [
        AVATAR_PATH,
        os.path.join(HOME, ".face"),
        os.path.join(HOME, ".face.icon"),
    ]
    steam = os.path.join(HOME, ".local/share/Steam/config/avatarcache")
    if os.path.isdir(steam):
        files = sorted(f for f in os.listdir(steam) if f.endswith(".png"))
        candidates += [os.path.join(steam, f) for f in files]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def load_user_settings():
    defaults = {"name": git_user_name(), "handle": "@" + os.environ.get("USER", "user")}
    data = load_json(USER_JSON, defaults)
    data.setdefault("name", defaults["name"])
    data.setdefault("handle", defaults["handle"])
    return data


# ── desktop, autostart, network, bluetooth and system helpers ──────────────


def read_desktop_entry(path):
    parser = configparser.RawConfigParser(interpolation=None, strict=False)
    parser.optionxform = str
    try:
        parser.read(path, encoding="utf-8")
    except Exception:
        return {}
    if not parser.has_section("Desktop Entry"):
        return {}
    return {key.strip(): value.strip() for key, value in parser.items("Desktop Entry")}


def desktop_true(value):
    return str(value or "").strip().lower() in ("1", "true", "yes")


def scan_desktop_apps():
    seen = set()
    apps = []
    for directory in APPLICATION_DIRS:
        if not os.path.isdir(directory):
            continue
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            continue
        for name in names:
            if not name.endswith(".desktop") or name in seen:
                continue
            path = os.path.join(directory, name)
            if not os.path.isfile(path):
                continue
            seen.add(name)
            entry = read_desktop_entry(path)
            if not entry:
                continue
            if entry.get("Type", "Application") != "Application":
                continue
            if desktop_true(entry.get("Hidden")) or desktop_true(entry.get("NoDisplay")):
                continue
            title = entry.get("Name", "").strip()
            exec_line = entry.get("Exec", "").strip()
            if not title or not exec_line:
                continue
            mime = [m.strip().lower() for m in entry.get("MimeType", "").split(";") if m.strip()]
            categories = [c.strip() for c in entry.get("Categories", "").split(";") if c.strip()]
            apps.append(
                {
                    "id": name,
                    "path": path,
                    "name": title,
                    "comment": entry.get("Comment", "").strip(),
                    "exec": exec_line,
                    "icon": entry.get("Icon", "").strip(),
                    "mime": mime,
                    "categories": categories,
                }
            )
    apps.sort(key=lambda item: item["name"].lower())
    return apps


def list_autostart_entries():
    user_dir, system_dir = AUTOSTART_DIRS
    names = set()
    for directory in (user_dir, system_dir):
        if not os.path.isdir(directory):
            continue
        try:
            names.update(n for n in os.listdir(directory) if n.endswith(".desktop"))
        except OSError:
            pass
    entries = []
    for name in sorted(names):
        user_path = os.path.join(user_dir, name)
        system_path = os.path.join(system_dir, name)
        user_entry = read_desktop_entry(user_path) if os.path.isfile(user_path) else {}
        system_entry = read_desktop_entry(system_path) if os.path.isfile(system_path) else {}
        base = user_entry if user_entry else system_entry
        if not base:
            continue
        if base.get("Type", "Application") != "Application":
            continue
        title = base.get("Name") or system_entry.get("Name") or name[:-8]
        comment = base.get("Comment") or system_entry.get("Comment") or ""
        exec_line = base.get("Exec") or system_entry.get("Exec") or ""
        hidden_source = user_entry if user_entry else system_entry
        enabled_source = user_entry if user_entry else system_entry
        hidden = desktop_true(hidden_source.get("Hidden"))
        gnome_enabled = enabled_source.get("X-GNOME-Autostart-enabled")
        if gnome_enabled is not None and not desktop_true(gnome_enabled):
            hidden = True
        entries.append(
            {
                "id": name,
                "name": title,
                "comment": comment,
                "exec": exec_line,
                "enabled": not hidden,
                "user_path": user_path if os.path.isfile(user_path) else None,
                "system_path": system_path if os.path.isfile(system_path) else None,
            }
        )
    entries.sort(key=lambda item: (item["user_path"] is None, item["name"].lower()))
    return entries


def set_desktop_text_key(text, key, value):
    line = f"{key}={value}"
    pattern = re.compile(r"(?m)^" + re.escape(key) + r"=.*$")
    if pattern.search(text):
        return pattern.sub(line, text, count=1)
    if re.search(r"(?m)^\[Desktop Entry\]\s*$", text):
        return re.sub(r"(?m)^\[Desktop Entry\]\s*$", "[Desktop Entry]\n" + line, text, count=1)
    return "[Desktop Entry]\n" + line + "\n" + text


def set_autostart_enabled(entry, enabled):
    user_dir, _system_dir = AUTOSTART_DIRS
    ensure_dir(user_dir)
    path = entry.get("user_path")
    if path and os.path.isfile(path):
        source = path
    elif entry.get("system_path") and os.path.isfile(entry["system_path"]):
        source = entry["system_path"]
        path = os.path.join(user_dir, entry["id"])
    else:
        return False, "Autostart file not found"
    try:
        with open(source, encoding="utf-8") as handle:
            text = handle.read()
        text = set_desktop_text_key(text, "Hidden", "false" if enabled else "true")
        text = set_desktop_text_key(
            text, "X-GNOME-Autostart-enabled", "true" if enabled else "false"
        )
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text if text.endswith("\n") else text + "\n")
        return True, os.path.basename(path)
    except Exception as exc:
        return False, str(exc)


def add_autostart_app(app):
    user_dir, _system_dir = AUTOSTART_DIRS
    ensure_dir(user_dir)
    target = os.path.join(user_dir, app["id"])
    if os.path.exists(target):
        return False, f"{app['id']} is already in autostart"
    try:
        with open(app["path"], encoding="utf-8") as handle:
            text = handle.read()
        text = set_desktop_text_key(text, "Hidden", "false")
        text = set_desktop_text_key(text, "X-GNOME-Autostart-enabled", "true")
        with open(target, "w", encoding="utf-8") as handle:
            handle.write(text if text.endswith("\n") else text + "\n")
        return True, app["id"]
    except Exception as exc:
        return False, str(exc)


def niri_startup_commands():
    commands = []
    try:
        with open(NIRI_CONFIG, encoding="utf-8") as handle:
            for line in handle:
                match = re.match(r"^\s*spawn(?:-sh)?-at-startup\s+(.+)$", line)
                if not match:
                    continue
                quoted = re.findall(r'"((?:[^"\\]|\\.)*)"', match.group(1))
                command = " ".join(quoted) if quoted else match.group(1).strip()
                if command:
                    commands.append(command)
    except OSError:
        pass
    return commands


def nmcli_fields(line):
    return [part.replace("\\:", ":").replace("\\\\", "\\") for part in re.split(r"(?<!\\):", line)]


def network_devices():
    proc = run(
        ["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"],
        timeout=6,
    )
    devices = []
    if proc.returncode != 0:
        return devices, (proc.stderr or proc.stdout or "").strip()
    for line in proc.stdout.splitlines():
        parts = nmcli_fields(line)
        if len(parts) < 4 or parts[1] == "loopback":
            continue
        devices.append(
            {
                "device": parts[0],
                "type": parts[1],
                "state": parts[2],
                "connection": parts[3],
            }
        )
    return devices, ""


def wifi_radio_enabled():
    proc = run(["nmcli", "radio", "wifi"], timeout=4)
    if proc.returncode != 0:
        return False
    return proc.stdout.strip().lower() == "enabled"


def wifi_networks():
    proc = run(
        [
            "nmcli",
            "-t",
            "-f",
            "IN-USE,SSID,SIGNAL,SECURITY",
            "device",
            "wifi",
            "list",
            "--rescan",
            "yes",
        ],
        timeout=12,
    )
    if proc.returncode != 0:
        text = (proc.stderr or proc.stdout or "").strip()
        if "No Wi-Fi device" in text or "Wi-Fi" in text and "not found" in text.lower():
            return [], "No Wi-Fi adapter available"
        return [], text or "Could not scan Wi-Fi"
    best = {}
    for line in proc.stdout.splitlines():
        parts = nmcli_fields(line)
        if len(parts) < 4:
            continue
        ssid = parts[1].strip()
        if not ssid:
            continue
        try:
            signal = int(parts[2] or 0)
        except ValueError:
            signal = 0
        security = parts[3].strip()
        if security in ("--", ""):
            security = ""
        current = best.get(ssid)
        if current is None or signal > current["signal"]:
            best[ssid] = {
                "ssid": ssid,
                "signal": signal,
                "security": security,
                "active": parts[0].strip() == "*",
            }
    networks = sorted(best.values(), key=lambda item: (item["active"], item["signal"]), reverse=True)
    return networks, ""


BLUEMAN_SITE = os.path.join(HOME, ".local/opt/blueman/usr/lib/python3.14/site-packages")
_BLUEMAN_BACKEND = None
BT_SCAN_SECONDS = 8
BLUETOOTH_AGENT_XML = """<node>
  <interface name="org.bluez.Agent1">
    <method name="Release"/>
    <method name="RequestPinCode">
      <arg type="o" direction="in"/>
      <arg type="s" direction="out"/>
    </method>
    <method name="DisplayPinCode">
      <arg type="o" direction="in"/>
      <arg type="s" direction="in"/>
    </method>
    <method name="RequestPasskey">
      <arg type="o" direction="in"/>
      <arg type="u" direction="out"/>
    </method>
    <method name="DisplayPasskey">
      <arg type="o" direction="in"/>
      <arg type="u" direction="in"/>
      <arg type="q" direction="in"/>
    </method>
    <method name="RequestConfirmation">
      <arg type="o" direction="in"/>
      <arg type="u" direction="in"/>
    </method>
    <method name="RequestAuthorization">
      <arg type="o" direction="in"/>
    </method>
    <method name="AuthorizeService">
      <arg type="o" direction="in"/>
      <arg type="s" direction="in"/>
    </method>
    <method name="Cancel"/>
  </interface>
</node>"""


def blueman_backend():
    """Load Blueman's BlueZ D-Bus backend from the user-local install."""
    global _BLUEMAN_BACKEND
    if _BLUEMAN_BACKEND is not None:
        return _BLUEMAN_BACKEND
    if not os.path.isdir(BLUEMAN_SITE):
        raise RuntimeError("Blueman backend is not installed")
    if BLUEMAN_SITE not in sys.path:
        sys.path.insert(0, BLUEMAN_SITE)
    from blueman.bluez.Manager import Manager
    from blueman.bluez.Adapter import Adapter
    from blueman.bluez.Device import Device
    from blueman.bluez.AgentManager import AgentManager
    from blueman.bluez.errors import BluezDBusException, DBusNoSuchAdapterError

    _BLUEMAN_BACKEND = (Manager, Adapter, Device, AgentManager, BluezDBusException, DBusNoSuchAdapterError)
    return _BLUEMAN_BACKEND


def bluetooth_prop(obj, key, default=None):
    try:
        value = obj[key]
        return default if value is None else value
    except Exception:
        return default


def bluetooth_status():
    try:
        Manager, _Adapter, _Device, _AgentManager, _BluezError, _NoAdapter = blueman_backend()
        adapter = Manager().get_adapter()
        info = {
            "Address": bluetooth_prop(adapter, "Address", ""),
            "Name": bluetooth_prop(adapter, "Name", ""),
            "Alias": bluetooth_prop(adapter, "Alias", ""),
            "Powered": "yes" if bluetooth_prop(adapter, "Powered", False) else "no",
            "Discoverable": "yes" if bluetooth_prop(adapter, "Discoverable", False) else "no",
            "Pairable": "yes" if bluetooth_prop(adapter, "Pairable", False) else "no",
            "Discovering": "yes" if bluetooth_prop(adapter, "Discovering", False) else "no",
            "DiscoverableTimeout": bluetooth_prop(adapter, "DiscoverableTimeout", 0),
            "path": adapter.get_object_path(),
        }
        return info, ""
    except Exception as exc:
        return {}, str(exc)


def bluetooth_name_is_mac(name):
    return bool(re.fullmatch(r"([0-9A-Fa-f]{2}[-:]){5}[0-9A-Fa-f]{2}", (name or "").strip()))


def bluetooth_display_name(raw_name, info, address_type):
    candidates = [info.get("Name", ""), info.get("Alias", ""), raw_name]
    for candidate in candidates:
        candidate = (candidate or "").strip()
        if candidate and not bluetooth_name_is_mac(candidate):
            return candidate
    if address_type == "random":
        return "Unnamed LE device"
    return "Unknown Bluetooth device"


def bluetooth_devices():
    try:
        Manager, _Adapter, _Device, _AgentManager, _BluezError, _NoAdapter = blueman_backend()
        manager = Manager()
        adapters = manager.get_adapters()
        if not adapters:
            return []
        adapter_path = adapters[0].get_object_path()
        devices = []
        for device in manager.get_devices(adapter_path):
            mac = str(bluetooth_prop(device, "Address", ""))
            if not mac:
                continue
            name = str(bluetooth_prop(device, "Name", "") or "")
            alias = str(bluetooth_prop(device, "Alias", "") or "")
            raw_type = bluetooth_prop(device, "AddressType", "public")
            if isinstance(raw_type, str):
                address_type = raw_type.lower()
            elif isinstance(raw_type, int):
                address_type = "random" if raw_type == 1 else "public"
            else:
                address_type = "public"
            raw_name = alias or name
            devices.append(
                {
                    "mac": mac,
                    "path": device.get_object_path(),
                    "name": bluetooth_display_name(raw_name, {"Name": name, "Alias": alias}, address_type),
                    "raw_name": raw_name,
                    "address_type": address_type,
                    "connected": bool(bluetooth_prop(device, "Connected", False)),
                    "paired": bool(bluetooth_prop(device, "Paired", False)),
                    "trusted": bool(bluetooth_prop(device, "Trusted", False)),
                }
            )
        devices.sort(key=lambda item: (not item["paired"], not item["connected"], item["name"].lower()))
        return devices
    except Exception:
        return []


def cpu_governor_status():
    paths = sorted(glob.glob("/sys/devices/system/cpu/cpu*/cpufreq/scaling_governor"))
    if not paths:
        return "", []
    try:
        with open(paths[0], encoding="utf-8") as handle:
            current = handle.read().strip()
    except OSError:
        current = ""
    available = []
    try:
        with open(paths[0].replace("scaling_governor", "scaling_available_governors"), encoding="utf-8") as handle:
            available = handle.read().split()
    except OSError:
        pass
    if current and current not in available:
        available.insert(0, current)
    return current, available


def apply_sysfs_values(paths, value):
    if not paths:
        return False, "No sysfs controls found"
    if os.geteuid() == 0:
        try:
            for path in paths:
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(value + "\n")
            return True, "Applied"
        except Exception as exc:
            return False, str(exc)
    if not shutil.which("pkexec"):
        return False, "Administrator authentication (pkexec) is not available"
    script = 'v="$1"; shift; for f in "$@"; do printf "%s\\n" "$v" > "$f" || exit 1; done'
    try:
        proc = run(["pkexec", "sh", "-c", script, "sh", value] + paths, timeout=60)
    except Exception as exc:
        return False, str(exc)
    if proc.returncode == 0:
        return True, "Applied"
    return False, (proc.stderr or proc.stdout or "Authentication cancelled").strip()


def apply_cpu_governor(value):
    paths = sorted(glob.glob("/sys/devices/system/cpu/cpu*/cpufreq/scaling_governor"))
    return apply_sysfs_values(paths, value)


def platform_profile_status():
    path = "/sys/firmware/acpi/platform_profile"
    choices_path = "/sys/firmware/acpi/platform_profile_choices"
    if not os.path.isfile(path):
        return "", []
    try:
        with open(path, encoding="utf-8") as handle:
            current = handle.read().strip()
    except OSError:
        current = ""
    choices = []
    try:
        with open(choices_path, encoding="utf-8") as handle:
            choices = handle.read().split()
    except OSError:
        pass
    return current, choices


def cpu_temperature():
    readings = []
    for path in glob.glob("/sys/class/hwmon/hwmon*/temp*_input"):
        try:
            with open(path, encoding="utf-8") as handle:
                value = int(handle.read().strip()) / 1000.0
            if 0 < value < 150:
                readings.append(value)
        except Exception:
            continue
    return max(readings) if readings else None


def memory_usage():
    values = {}
    try:
        with open("/proc/meminfo", encoding="utf-8") as handle:
            for line in handle:
                key, _, rest = line.partition(":")
                values[key] = rest.strip()
    except OSError:
        return 0, 0
    def kb(key):
        try:
            return int(values.get(key, "0 kB").split()[0])
        except Exception:
            return 0
    total = kb("MemTotal")
    available = kb("MemAvailable")
    return max(0, total - available), total


def system_uptime():
    try:
        with open("/proc/uptime", encoding="utf-8") as handle:
            seconds = int(float(handle.read().split()[0]))
    except Exception:
        return ""
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    return (f"{days}d " if days else "") + f"{hours}h {minutes}m"


def system_summary():
    info = {}
    try:
        with open("/etc/os-release", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("PRETTY_NAME="):
                    info["distro"] = line.split("=", 1)[1].strip().strip('"')
                    break
    except OSError:
        pass
    info["hostname"] = os.uname().nodename
    info["kernel"] = os.uname().release
    info["uptime"] = system_uptime()
    used, total = memory_usage()
    info["memory"] = f"{used / 1024 / 1024:.1f} / {total / 1024 / 1024:.1f} GiB" if total else "—"
    try:
        info["load"] = " ".join(f"{v:.2f}" for v in os.getloadavg())
    except OSError:
        info["load"] = "—"
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as handle:
            for line in handle:
                if line.lower().startswith("model name"):
                    info["cpu"] = line.split(":", 1)[1].strip()
                    break
    except OSError:
        pass
    info.setdefault("cpu", "Unknown CPU")
    info["cores"] = os.cpu_count() or 0
    return info


def user_services():
    proc = run(
        [
            "systemctl",
            "--user",
            "list-units",
            "--type=service",
            "--state=running",
            "--no-legend",
            "--plain",
        ],
        timeout=8,
    )
    services = []
    if proc.returncode != 0:
        return services
    for line in proc.stdout.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 4:
            continue
        unit, load_state, active, sub = parts[:4]
        description = parts[4] if len(parts) > 4 else ""
        services.append(
            {
                "unit": unit,
                "load": load_state,
                "active": active,
                "sub": sub,
                "description": description,
            }
        )
    return services


def xdg_default_for(mime):
    proc = run(["xdg-mime", "query", "default", mime], timeout=4)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def set_xdg_default(mime, desktop_id):
    proc = run(["xdg-mime", "default", desktop_id, mime], timeout=6)
    return proc.returncode == 0, (proc.stderr or proc.stdout or "").strip()


def git_email():
    proc = run(["git", "config", "--global", "user.email"], timeout=4)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def launch_desktop_app(app):
    try:
        backend = GioUnix if GioUnix is not None else Gio
        info = backend.DesktopAppInfo.new_from_filename(app["path"])
        if info is not None:
            info.launch([], None)
            return True
    except Exception:
        pass
    try:
        subprocess.Popen(
            ["gtk-launch", app["id"]],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except Exception:
        return False


class RoundedAvatar(Gtk.DrawingArea):
    def __init__(self, size=120, radius=20):
        super().__init__()
        self.radius = radius
        self.pixbuf = None
        self.set_size_request(size, size)
        self.connect("draw", self.on_draw)

    @staticmethod
    def rounded_rect(cr, x, y, w, h, r):
        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
        cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
        cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()

    def set_path(self, path):
        self.pixbuf = None
        if path and os.path.isfile(path):
            try:
                self.pixbuf = GdkPixbuf.Pixbuf.new_from_file(path)
            except Exception:
                self.pixbuf = None
        self.queue_draw()
        self.set_opacity(0.0)
        fade_in(self, duration=300, easing=ease_out_quint)

    def on_draw(self, widget, cr):
        width = widget.get_allocated_width()
        height = widget.get_allocated_height()
        radius = self.radius
        cr.save()
        self.rounded_rect(cr, 1, 1, width - 2, height - 2, radius)
        cr.set_source_rgba(0.10, 0.10, 0.11, 1.0)
        cr.fill()
        cr.restore()
        if self.pixbuf is not None:
            cr.save()
            self.rounded_rect(cr, 0, 0, width, height, radius)
            cr.clip()
            pw, ph = self.pixbuf.get_width(), self.pixbuf.get_height()
            scale = max(width / pw, height / ph)
            dw, dh = pw * scale, ph * scale
            cr.translate((width - dw) / 2, (height - dh) / 2)
            cr.scale(scale, scale)
            Gdk.cairo_set_source_pixbuf(cr, self.pixbuf, 0, 0)
            cr.paint()
            cr.restore()
        cr.save()
        self.rounded_rect(cr, 1.25, 1.25, width - 2.5, height - 2.5, radius - 1)
        cr.set_source_rgba(1, 1, 1, 0.28)
        cr.set_line_width(2)
        cr.stroke()
        cr.restore()
        return False


class CrosshairPreview(Gtk.DrawingArea):
    """Live preview of the crosshair overlay in a rounded dark frame."""

    def __init__(self):
        super().__init__()
        self.cfg = dict(xhair.DEFAULT_CONFIG)
        self.set_size_request(260, 260)
        self.set_halign(Gtk.Align.CENTER)
        self.connect("draw", self._draw)

    def set_config(self, cfg):
        self.cfg = xhair.normalize_config(cfg)
        self.queue_draw()

    @staticmethod
    def rounded_rect(cr, x, y, w, h, r):
        r = min(r, w / 2.0, h / 2.0)
        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
        cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
        cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()

    def _draw(self, widget, cr):
        w = float(widget.get_allocated_width())
        h = float(widget.get_allocated_height())
        self.rounded_rect(cr, 1.0, 1.0, w - 2.0, h - 2.0, 16.0)
        cr.set_source_rgba(0.055, 0.055, 0.055, 0.92)
        cr.fill_preserve()
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.10)
        cr.set_line_width(1.0)
        cr.stroke()
        # Subtle center guides so the crosshair alignment is easy to judge.
        cr.save()
        self.rounded_rect(cr, 1.0, 1.0, w - 2.0, h - 2.0, 16.0)
        cr.clip()
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.05)
        cr.set_line_width(1.0)
        cr.move_to(w / 2.0, 18.0)
        cr.line_to(w / 2.0, h - 18.0)
        cr.move_to(18.0, h / 2.0)
        cr.line_to(w - 18.0, h / 2.0)
        cr.stroke()
        xhair.draw_crosshair(cr, self.cfg, w / 2.0, h / 2.0)
        cr.restore()
        return False


class SettingsApp(Gtk.Window):
    def __init__(self, initial_page="wallpaper"):
        super().__init__(title="Niri Settings")
        self.set_default_size(1040, 730)
        self.set_decorated(False)
        self.set_app_paintable(True)
        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None and screen.is_composited():
            self.set_visual(visual)
        self.set_name("niri-settings")
        self.provider = None
        self.load_css()

        self.wallpapers = []
        self.wallpaper_buttons = {}
        self.applying_wallpaper = False
        self.user_avatar_selection = None
        self.outputs = {}
        self.saved_monitors = load_json(MONITORS_JSON, {})
        self.selected_monitor = None
        self.monitor_widgets = {}
        self.closing = False
        self.current_page = None
        self.page_order = [
            "wallpaper", "user", "desktop", "idle",
            "notifications", "terminal", "crosshair", "monitors",
            "network", "bluetooth", "performance", "system",
            "apps", "startup", "email", "ai",
        ]
        self.page_widgets = {}
        self.desktop_apps = []
        self.autostart_entries = []
        self.wifi_entries = []
        self.bluetooth_entries = []
        self._wired = set()
        self._dnd_guard = False
        self._xhair_loading = False

        self.build_ui()
        self.connect("key-press-event", self.on_key)
        self.load_wallpaper_prefs()
        self.load_user_form()
        self.load_desktop_form()
        self.load_idle_form()
        self.load_notifications_form()
        self.load_terminal_form()
        self.load_crosshair_form()
        self.refresh_monitors()
        self.load_ai_form()
        self.attach_action_animations()
        self.show_all()
        self.show_page(initial_page)
        self.play_intro()

    # ── styling ────────────────────────────────────────────────────────────
    def load_css(self):
        screen = Gdk.Screen.get_default()
        provider = Gtk.CssProvider()
        try:
            provider.load_from_path(STYLE_PATH)
        except Exception as exc:
            print(f"niri-settings: CSS: {exc}", file=sys.stderr)
            return
        if self.provider is not None:
            Gtk.StyleContext.remove_provider_for_screen(screen, self.provider)
        Gtk.StyleContext.add_provider_for_screen(
            screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_USER + 1
        )
        self.provider = provider

    def on_key(self, _widget, event):
        if event.keyval == Gdk.KEY_Escape:
            self.close_animated()
            return True
        return False

    def play_intro(self):
        if self.root_box is not None:
            self.root_box.set_opacity(0.0)
            fade_in(self.root_box, duration=300, easing=ease_out_quint)

    def close_animated(self):
        if self.closing:
            return
        self.closing = True
        fade_out(self.root_box, duration=170, easing=ease_in_cubic, on_done=self.destroy)

    # ── action feedback animations ─────────────────────────────────────────
    def pulse_widget(self, widget, low=0.68, duration=170):
        try:
            if not widget.get_visible():
                return
            widget.set_opacity(low)
            fade_in(widget, duration=duration, from_opacity=low, easing=ease_out_quint)
        except Exception:
            pass

    def pulse_status(self, label, text=None, kind=None, duration=240):
        if text is not None:
            label.set_text(text)
        ctx = label.get_style_context()
        if kind == "ok":
            ctx.add_class("ok")
            ctx.remove_class("err")
        elif kind == "err":
            ctx.add_class("err")
            ctx.remove_class("ok")
        elif kind == "normal":
            ctx.remove_class("ok")
            ctx.remove_class("err")
        label.set_opacity(0.35)
        fade_in(label, duration=duration, from_opacity=0.35, easing=ease_out_quint)

    def wire_widget_feedback(self, widget):
        if widget in self._wired:
            return
        if isinstance(widget, Gtk.Button):
            self._wired.add(widget)
            widget.connect("clicked", lambda _b, w=widget: self.pulse_widget(w, 0.68, 180))
        elif isinstance(widget, Gtk.Switch):
            self._wired.add(widget)
            widget.connect("notify::active", lambda w, _p: self.pulse_widget(w, 0.78, 160))
        elif isinstance(widget, Gtk.ComboBox):
            self._wired.add(widget)
            widget.connect("changed", lambda w: self.pulse_widget(w, 0.65, 180))

    def attach_action_animations(self):
        def visit(widget):
            self.wire_widget_feedback(widget)
            if isinstance(widget, Gtk.Container):
                for child in widget.get_children():
                    visit(child)

        visit(self)

    @staticmethod
    def field_label(text):
        label = Gtk.Label(label=text)
        label.get_style_context().add_class("section-title")
        label.set_halign(Gtk.Align.START)
        return label

    @staticmethod
    def make_spin(lo, hi, step=1, digits=0, value=0):
        spin = Gtk.SpinButton.new_with_range(lo, hi, step)
        spin.set_digits(digits)
        spin.set_numeric(True)
        spin.set_value(value)
        spin.set_hexpand(True)
        return spin

    @staticmethod
    def make_switch(active=False):
        switch = Gtk.Switch()
        switch.set_active(active)
        switch.set_halign(Gtk.Align.START)
        return switch

    @staticmethod
    def make_combo(items, active=None):
        combo = Gtk.ComboBoxText()
        for item in items:
            combo.append_text(item)
        if active in items:
            combo.set_active(items.index(active))
        elif items:
            combo.set_active(0)
        combo.set_hexpand(True)
        return combo

    def grid_row(self, grid, row, label, widget):
        label_widget = Gtk.Label(label=label)
        label_widget.set_halign(Gtk.Align.START)
        label_widget.get_style_context().add_class("muted")
        grid.attach(label_widget, 0, row, 1, 1)
        grid.attach(widget, 1, row, 1, 1)

    @staticmethod
    def make_card(title=None):
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.get_style_context().add_class("card")
        card.set_hexpand(True)
        if title:
            heading = Gtk.Label(label=title)
            heading.get_style_context().add_class("section-title")
            heading.set_halign(Gtk.Align.START)
            card.pack_start(heading, False, False, 0)
        return card

    def wrap_scroll(self, child):
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_hexpand(True)
        scroll.set_vexpand(True)
        scroll.add(child)
        return scroll

    # section was duplicate; existing field_label below intentionally removed by caller

    # ── layout ─────────────────────────────────────────────────────────────
    def build_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        root.get_style_context().add_class("root-bg")
        root.set_hexpand(True)
        root.set_vexpand(True)
        self.root_box = root

        # Sidebar
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sidebar.get_style_context().add_class("sidebar")
        sidebar.set_size_request(236, -1)

        brand = Gtk.Label(label="NIRI SETTINGS")
        brand.get_style_context().add_class("brand-title")
        brand.set_halign(Gtk.Align.START)
        sidebar.pack_start(brand, False, False, 0)

        sub = Gtk.Label(label="duckshell · monochrome")
        sub.get_style_context().add_class("brand-sub")
        sub.set_halign(Gtk.Align.START)
        sidebar.pack_start(sub, False, False, 0)

        self.nav_buttons = {}
        nav_items = [
            ("wallpaper", "", "Wallpaper"),
            ("user", "", "User"),
            ("desktop", "", "Desktop"),
            ("idle", "", "Idle & Lock"),
            ("notifications", "", "Notifications"),
            ("terminal", "", "Terminal & Launcher"),
            ("crosshair", "", "Crosshair"),
            ("monitors", "", "Monitors"),
            ("network", "", "Network"),
            ("bluetooth", "", "Bluetooth"),
            ("performance", "", "Performance"),
            ("system", "", "System"),
            ("apps", "", "Apps"),
            ("startup", "", "Startup Apps"),
            ("email", "", "Email"),
            ("ai", "", "Local AI"),
        ]
        nav_scroll = Gtk.ScrolledWindow()
        nav_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        nav_scroll.set_vexpand(True)
        nav_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        nav_scroll.add(nav_box)
        for key, icon, label in nav_items:
            button = Gtk.Button()
            button.get_style_context().add_class("nav-button")
            button.set_relief(Gtk.ReliefStyle.NONE)
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.set_halign(Gtk.Align.START)
            icon_label = Gtk.Label(label=icon)
            icon_label.get_style_context().add_class("nav-icon")
            row.pack_start(icon_label, False, False, 0)
            row.pack_start(Gtk.Label(label=label), False, False, 0)
            button.add(row)
            button.connect("clicked", lambda _b, k=key: self.show_page(k))
            nav_box.pack_start(button, False, False, 0)
            self.nav_buttons[key] = button
        sidebar.pack_start(nav_scroll, True, True, 0)

        footer = Gtk.Label(label="Mod+Alt+S settings\nMod+Alt+W wallpaper\nMod+Alt+C crosshair\nMod+N control centre\nMod+Shift+X AI")
        footer.get_style_context().add_class("sidebar-footer")
        footer.set_justify(Gtk.Justification.LEFT)
        footer.set_halign(Gtk.Align.START)
        sidebar.pack_end(footer, False, False, 0)

        root.pack_start(sidebar, False, False, 0)

        # Main column
        main_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        main_col.set_hexpand(True)
        main_col.set_vexpand(True)

        header_event = Gtk.EventBox()
        header_event.connect("button-press-event", self.on_header_press)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        header.get_style_context().add_class("page-header")
        header.set_hexpand(True)

        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title_box.set_hexpand(True)
        self.page_title = Gtk.Label(label="Wallpaper")
        self.page_title.get_style_context().add_class("page-title")
        self.page_title.set_halign(Gtk.Align.START)
        self.page_desc = Gtk.Label(label="")
        self.page_desc.get_style_context().add_class("page-desc")
        self.page_desc.set_halign(Gtk.Align.START)
        title_box.pack_start(self.page_title, False, False, 0)
        title_box.pack_start(self.page_desc, False, False, 0)
        header.pack_start(title_box, True, True, 0)

        close = Gtk.Button(label="✕")
        close.get_style_context().add_class("close-button")
        close.set_relief(Gtk.ReliefStyle.NONE)
        close.set_valign(Gtk.Align.CENTER)
        close.connect("clicked", lambda _b: self.close_animated())
        header.pack_end(close, False, False, 0)
        header_event.add(header)
        main_col.pack_start(header_event, False, False, 0)

        self.stack = Gtk.Stack()
        self.stack.set_hexpand(True)
        self.stack.set_vexpand(True)
        self.stack.set_transition_type(Gtk.StackTransitionType.NONE)
        self.stack.set_transition_duration(280)
        pages = {
            "wallpaper": self.build_wallpaper_page(),
            "user": self.build_user_page(),
            "desktop": self.build_desktop_page(),
            "idle": self.build_idle_page(),
            "notifications": self.build_notifications_page(),
            "terminal": self.build_terminal_page(),
            "crosshair": self.build_crosshair_page(),
            "monitors": self.build_monitors_page(),
            "network": self.build_network_page(),
            "bluetooth": self.build_bluetooth_page(),
            "performance": self.build_performance_page(),
            "system": self.build_system_page(),
            "apps": self.build_apps_page(),
            "startup": self.build_startup_page(),
            "email": self.build_email_page(),
            "ai": self.build_ai_page(),
        }
        for name, widget in pages.items():
            self.page_widgets[name] = widget
            self.stack.add_named(widget, name)
        main_col.pack_start(self.stack, True, True, 0)

        root.pack_start(main_col, True, True, 0)
        self.add(root)

    def on_header_press(self, _widget, event):
        if event.button == 1:
            self.begin_move_drag(event.button, int(event.x_root), int(event.y_root), event.time)
            return True
        return False

    def show_page(self, page):
        if page not in self.nav_buttons:
            page = "wallpaper"
        if self.closing:
            return
        previous = self.current_page
        if previous is None:
            self.stack.set_transition_type(Gtk.StackTransitionType.NONE)
        elif previous != page:
            old_idx = self.page_order.index(previous) if previous in self.page_order else 0
            new_idx = self.page_order.index(page)
            self.stack.set_transition_type(
                Gtk.StackTransitionType.SLIDE_LEFT
                if new_idx > old_idx
                else Gtk.StackTransitionType.SLIDE_RIGHT
            )
            self.stack.set_transition_duration(300)
        if previous != page:
            self.stack.set_visible_child_name(page)
        self.current_page = page
        titles = {
            "wallpaper": ("Wallpaper", "Quick switcher — applies wallpaper, lock screen and a fresh monochrome palette"),
            "user": ("User", "Name, handle and profile picture used by the power menu"),
            "desktop": ("Desktop", "Compositor layout, glass effects, input and motion profile"),
            "idle": ("Idle & Lock", "Lock timers, display power and lock-screen appearance"),
            "notifications": ("Notifications", "Do Not Disturb, toast behaviour, placement and appearance"),
            "terminal": ("Terminal & Launcher", "Kitty appearance and Fuzzel launcher layout"),
            "crosshair": ("Crosshair", "Built-in gaming crosshair overlay — shape, size, gap, color and live preview"),
            "monitors": ("Monitors", "Dynamic output configuration — modes, scaling, rotation, position and VRR"),
            "network": ("Network", "Ethernet connections, Wi-Fi networks and radio status"),
            "bluetooth": ("Bluetooth", "Controller power, visibility, pairing and device connections"),
            "performance": ("Performance", "CPU frequency governor, platform profile and thermal status"),
            "system": ("System", "System information, user services and system monitor shortcuts"),
            "apps": ("Apps", "Default applications and installed application manager"),
            "startup": ("Startup Apps", "Automatic login applications and Niri startup commands"),
            "email": ("Email", "Default mailto handler, address and Git email integration"),
            "ai": ("Local AI", "Ollama model and Whisper voice input for the Mod+Shift+X assistant"),
        }
        self.page_title.set_text(titles[page][0])
        self.page_desc.set_text(titles[page][1])
        if previous is not None:
            self.page_title.set_opacity(0.35)
            self.page_desc.set_opacity(0.35)
            fade_in(self.page_title, duration=240, from_opacity=0.35, easing=ease_out_quint)
            fade_in(self.page_desc, duration=260, from_opacity=0.35, easing=ease_out_quint)
            if previous != page:
                target = self.page_widgets.get(page)
                if target is not None:
                    target.set_opacity(0.55)
                    fade_in(target, duration=260, from_opacity=0.55, easing=ease_out_quint)
            else:
                target = self.page_widgets.get(page)
                if target is not None:
                    self.pulse_widget(target, 0.88, 180)
        for key, button in self.nav_buttons.items():
            ctx = button.get_style_context()
            if key == page:
                ctx.add_class("active")
            else:
                ctx.remove_class("active")
            if key == page and previous != page:
                self.pulse_widget(button, 0.72, 220)
        refreshers = {
            "network": getattr(self, "refresh_network", None),
            "bluetooth": getattr(self, "refresh_bluetooth", None),
            "performance": getattr(self, "refresh_performance", None),
            "system": getattr(self, "refresh_system", None),
            "apps": getattr(self, "refresh_apps_page", None),
            "startup": getattr(self, "refresh_startup", None),
            "email": getattr(self, "refresh_email", None),
        }
        refresher = refreshers.get(page)
        if refresher is not None:
            try:
                refresher()
            except Exception as exc:
                print(f"niri-settings: refresh {page}: {exc}", file=sys.stderr)

    # ── shared list helpers ───────────────────────────────────────────────
    @staticmethod
    def clear_box(container):
        for child in container.get_children():
            child.destroy()

    def make_list_scroll(self, container, height=220):
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_shadow_type(Gtk.ShadowType.NONE)
        scroll.set_size_request(-1, height)
        scroll.add(container)
        return scroll

    def make_list_row(self, title, subtitle="", action=None):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.get_style_context().add_class("list-row")
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text.set_hexpand(True)
        title_label = Gtk.Label(label=title)
        title_label.get_style_context().add_class("row-title")
        title_label.set_halign(Gtk.Align.START)
        text.pack_start(title_label, False, False, 0)
        if subtitle:
            sub_label = Gtk.Label(label=subtitle)
            sub_label.get_style_context().add_class("row-sub")
            sub_label.set_halign(Gtk.Align.START)
            sub_label.set_line_wrap(True)
            sub_label.set_max_width_chars(76)
            text.pack_start(sub_label, False, False, 0)
        row.pack_start(text, True, True, 0)
        if action is not None:
            row.pack_end(action, False, False, 0)
        return row

    def fill_app_combo(self, combo, selected_id="", apps=None):
        apps = apps if apps is not None else getattr(self, "desktop_apps", [])
        combo.remove_all()
        seen = set()
        for app in apps:
            combo.append(app["id"], f"{app['name']} — {app['id']}")
            seen.add(app["id"])
        if selected_id and selected_id not in seen:
            combo.append(selected_id, f"{selected_id} (current / not listed)")
        if selected_id:
            combo.set_active_id(selected_id)
        elif apps:
            combo.append("", "— Select an application —")
            combo.set_active(len(apps))

    # ── network page ──────────────────────────────────────────────────────
    def build_network_page(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.get_style_context().add_class("page-body")
        cols = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        cols.set_vexpand(True)

        eth_card = self.make_card("ETHERNET")
        self.net_eth_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        eth_card.pack_start(self.net_eth_box, False, False, 0)
        eth_note = Gtk.Label(label="Managed by NetworkManager. Use the wired connection controls in your network profile to change IP settings.")
        eth_note.get_style_context().add_class("muted")
        eth_note.set_line_wrap(True)
        eth_note.set_halign(Gtk.Align.START)
        eth_card.pack_start(eth_note, False, False, 4)

        wifi_card = self.make_card("WI-FI")
        radio_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        radio_label = Gtk.Label(label="Wi-Fi radio")
        radio_label.set_halign(Gtk.Align.START)
        radio_label.set_hexpand(True)
        self.net_wifi_radio = self.make_switch(False)
        self.net_wifi_radio.connect("state-set", self.on_wifi_radio)
        radio_row.pack_start(radio_label, True, True, 0)
        radio_row.pack_end(self.net_wifi_radio, False, False, 0)
        wifi_card.pack_start(radio_row, False, False, 0)

        self.net_wifi_status = Gtk.Label(label="Checking Wi-Fi…")
        self.net_wifi_status.get_style_context().add_class("muted")
        self.net_wifi_status.set_halign(Gtk.Align.START)
        wifi_card.pack_start(self.net_wifi_status, False, False, 0)

        net_grid = Gtk.Grid()
        net_grid.set_column_spacing(12)
        net_grid.set_row_spacing(8)
        net_grid.set_hexpand(True)
        self.net_wifi_combo = Gtk.ComboBoxText()
        self.net_wifi_combo.set_hexpand(True)
        self.grid_row(net_grid, 0, "Network", self.net_wifi_combo)
        self.net_wifi_password = Gtk.Entry()
        self.net_wifi_password.set_placeholder_text("Password (if secured)")
        self.net_wifi_password.set_visibility(False)
        self.grid_row(net_grid, 1, "Password", self.net_wifi_password)
        wifi_card.pack_start(net_grid, False, False, 0)

        wifi_buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        scan = Gtk.Button(label="Scan")
        scan.get_style_context().add_class("secondary-button")
        scan.set_relief(Gtk.ReliefStyle.NONE)
        scan.connect("clicked", self.on_wifi_scan)
        wifi_buttons.pack_start(scan, False, False, 0)
        connect = Gtk.Button(label="Connect")
        connect.get_style_context().add_class("primary-button")
        connect.set_relief(Gtk.ReliefStyle.NONE)
        connect.connect("clicked", self.on_wifi_connect)
        wifi_buttons.pack_start(connect, False, False, 0)
        disconnect = Gtk.Button(label="Disconnect")
        disconnect.get_style_context().add_class("secondary-button")
        disconnect.set_relief(Gtk.ReliefStyle.NONE)
        disconnect.connect("clicked", self.on_wifi_disconnect)
        wifi_buttons.pack_end(disconnect, False, False, 0)
        wifi_card.pack_start(wifi_buttons, False, False, 2)

        cols.pack_start(eth_card, True, True, 0)
        cols.pack_start(wifi_card, True, True, 0)
        outer.pack_start(self.wrap_scroll(cols), True, True, 0)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        refresh = Gtk.Button(label="Refresh network status")
        refresh.get_style_context().add_class("secondary-button")
        refresh.set_relief(Gtk.ReliefStyle.NONE)
        refresh.connect("clicked", lambda _b: self.refresh_network())
        foot.pack_start(refresh, False, False, 0)
        self.network_status = Gtk.Label(label="")
        self.network_status.get_style_context().add_class("status")
        self.network_status.set_hexpand(True)
        self.network_status.set_halign(Gtk.Align.START)
        foot.pack_start(self.network_status, True, True, 0)
        outer.pack_start(foot, False, False, 0)
        return outer

    def refresh_network(self, message=None, kind=None):
        devices, error = network_devices()
        self.clear_box(self.net_eth_box)
        ethernet = [d for d in devices if d["type"] == "ethernet"]
        if not ethernet:
            label = Gtk.Label(label="No Ethernet adapters detected.")
            label.get_style_context().add_class("muted")
            label.set_halign(Gtk.Align.START)
            self.net_eth_box.pack_start(label, False, False, 0)
        for dev in ethernet:
            ip_text = ""
            proc = run(["nmcli", "-t", "-f", "IP4.ADDRESS", "device", "show", dev["device"]], timeout=4)
            if proc.returncode == 0:
                addresses = []
                for line in proc.stdout.splitlines():
                    if ":" in line:
                        addresses.append(line.split(":", 1)[1].strip())
                ip_text = ", ".join(a for a in addresses if a)
            sub = f"{dev['type']} · {dev['state']}"
            if dev["connection"]:
                sub += f" · {dev['connection']}"
            row = self.make_list_row(dev["device"], sub + (f"\nIP: {ip_text}" if ip_text else ""))
            self.net_eth_box.pack_start(row, False, False, 0)
        self.net_eth_box.show_all()

        wifi_devices = [d for d in devices if d["type"] == "wifi"]
        radio_enabled = wifi_radio_enabled()
        self._network_radio_guard = True
        self.net_wifi_radio.set_active(radio_enabled)
        self._network_radio_guard = False
        if not wifi_devices:
            self.net_wifi_status.set_text("No Wi-Fi adapter detected. Radio switch manages NetworkManager Wi-Fi globally.")
            self.net_wifi_combo.remove_all()
            self.net_wifi_combo.append("", "No Wi-Fi adapter available")
            self.net_wifi_combo.set_active(0)
            self.wifi_entries = []
        else:
            networks, wifi_error = wifi_networks()
            self.wifi_entries = networks
            self.net_wifi_combo.remove_all()
            if networks:
                for entry in networks:
                    security = entry["security"] or "open"
                    label = f"{entry['ssid']} · {entry['signal']}% · {security}" + (" · connected" if entry["active"] else "")
                    self.net_wifi_combo.append(entry["ssid"], label)
                active = next((n["ssid"] for n in networks if n["active"]), networks[0]["ssid"])
                self.net_wifi_combo.set_active_id(active)
            else:
                self.net_wifi_combo.append("", wifi_error or "No networks found")
                self.net_wifi_combo.set_active(0)
            active_dev = next((d for d in wifi_devices if d["state"].startswith("connected")), wifi_devices[0])
            status = f"{active_dev['device']} · {active_dev['state']}"
            if active_dev["connection"]:
                status += f" · {active_dev['connection']}"
            self.net_wifi_status.set_text(status)
        if message is not None:
            self.pulse_status(self.network_status, message, kind)
        elif error:
            self.pulse_status(self.network_status, error, "err")
        else:
            count = len(ethernet)
            self.pulse_status(
                self.network_status,
                f"{count} Ethernet adapter(s), {len(wifi_devices)} Wi-Fi adapter(s).",
                "ok",
            )

    def on_wifi_radio(self, _switch, state):
        if getattr(self, "_network_radio_guard", False):
            return False
        proc = run(["nmcli", "radio", "wifi", "on" if state else "off"], timeout=6)
        if proc.returncode == 0:
            self.refresh_network("Wi-Fi radio on." if state else "Wi-Fi radio off.", "ok")
        else:
            self.pulse_status(self.network_status, (proc.stderr or proc.stdout or "Could not change Wi-Fi radio").strip(), "err")
        return False

    def on_wifi_scan(self, _button):
        self.pulse_status(self.network_status, "Scanning Wi-Fi networks…", "normal")
        self.refresh_network()

    def on_wifi_connect(self, _button):
        ssid = self.net_wifi_combo.get_active_id() or ""
        if not ssid:
            self.pulse_status(self.network_status, "Select a Wi-Fi network first.", "err")
            return
        entry = next((e for e in self.wifi_entries if e["ssid"] == ssid), None)
        password = self.net_wifi_password.get_text()
        args = ["nmcli", "device", "wifi", "connect", ssid]
        if password:
            args += ["password", password]
        elif entry and entry.get("security"):
            self.pulse_status(self.network_status, f"Enter the password for {ssid}.", "err")
            return
        self.pulse_status(self.network_status, f"Connecting to {ssid}…", "normal")
        proc = run(args, timeout=25)
        if proc.returncode == 0:
            self.net_wifi_password.set_text("")
            self.refresh_network(f"Connected to {ssid}.", "ok")
        else:
            reason = (proc.stderr or proc.stdout or "Connection failed").strip().splitlines()
            self.pulse_status(self.network_status, reason[-1][:160] if reason else "Connection failed", "err")

    def on_wifi_disconnect(self, _button):
        devices, _error = network_devices()
        active = next((d for d in devices if d["type"] == "wifi" and d["state"].startswith("connected")), None)
        if not active:
            self.pulse_status(self.network_status, "No active Wi-Fi connection.", "err")
            return
        proc = run(["nmcli", "device", "disconnect", active["device"]], timeout=10)
        if proc.returncode == 0:
            self.refresh_network("Disconnected Wi-Fi.", "ok")
        else:
            self.pulse_status(self.network_status, (proc.stderr or proc.stdout or "Disconnect failed").strip(), "err")

    # ── bluetooth page (Blueman backend) ──────────────────────────────────
    BT_AGENT_PATH = "/com/duckshell/niri_settings/agent"

    def build_bluetooth_page(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.get_style_context().add_class("page-body")
        cols = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        cols.set_vexpand(True)

        ctrl_card = self.make_card("CONTROLLER")
        self.bt_alias_label = Gtk.Label(label="Checking Bluetooth…")
        self.bt_alias_label.get_style_context().add_class("row-title")
        self.bt_alias_label.set_halign(Gtk.Align.START)
        ctrl_card.pack_start(self.bt_alias_label, False, False, 0)
        bt_grid = Gtk.Grid()
        bt_grid.set_column_spacing(12)
        bt_grid.set_row_spacing(8)
        self.bt_power_switch = self.make_switch(False)
        self.bt_power_switch.connect("state-set", lambda _s, state: self.on_bt_toggle("power", state))
        self.bt_discoverable_switch = self.make_switch(False)
        self.bt_discoverable_switch.connect("state-set", lambda _s, state: self.on_bt_toggle("discoverable", state))
        self.bt_pairable_switch = self.make_switch(False)
        self.bt_pairable_switch.connect("state-set", lambda _s, state: self.on_bt_toggle("pairable", state))
        for row, (label, widget) in enumerate((
            ("Powered", self.bt_power_switch),
            ("Discoverable", self.bt_discoverable_switch),
            ("Pairable", self.bt_pairable_switch),
        )):
            self.grid_row(bt_grid, row, label, widget)
        ctrl_card.pack_start(bt_grid, False, False, 0)
        self.bt_scan_button = Gtk.Button(label=f"Scan for devices ({BT_SCAN_SECONDS}s)")
        self.bt_scan_button.get_style_context().add_class("primary-button")
        self.bt_scan_button.set_relief(Gtk.ReliefStyle.NONE)
        self.bt_scan_button.connect("clicked", self.on_bt_scan)
        ctrl_card.pack_start(self.bt_scan_button, False, False, 2)
        self.bt_cancel_button = Gtk.Button(label="Cancel pairing")
        self.bt_cancel_button.get_style_context().add_class("secondary-button")
        self.bt_cancel_button.set_relief(Gtk.ReliefStyle.NONE)
        self.bt_cancel_button.connect("clicked", self.on_bt_cancel_pair)
        self.bt_cancel_button.set_no_show_all(True)
        self.bt_cancel_button.set_visible(False)
        ctrl_card.pack_start(self.bt_cancel_button, False, False, 0)
        self.bt_controller_note = Gtk.Label(label="")
        self.bt_controller_note.get_style_context().add_class("muted")
        self.bt_controller_note.set_line_wrap(True)
        self.bt_controller_note.set_halign(Gtk.Align.START)
        ctrl_card.pack_start(self.bt_controller_note, False, False, 0)

        devices_card = self.make_card("DEVICES")
        self.bt_devices_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        devices_card.pack_start(self.make_list_scroll(self.bt_devices_box, 260), True, True, 0)
        top_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        refresh = Gtk.Button(label="Refresh devices")
        refresh.get_style_context().add_class("secondary-button")
        refresh.set_relief(Gtk.ReliefStyle.NONE)
        refresh.connect("clicked", lambda _b: self.refresh_bluetooth())
        top_btns.pack_start(refresh, False, False, 0)
        open_manager = Gtk.Button(label="Open Bluetooth Manager")
        open_manager.get_style_context().add_class("secondary-button")
        open_manager.set_relief(Gtk.ReliefStyle.NONE)
        open_manager.connect("clicked", lambda _b: self.open_bluetooth_manager())
        top_btns.pack_start(open_manager, False, False, 0)
        devices_card.pack_start(top_btns, False, False, 2)

        cols.pack_start(ctrl_card, True, True, 0)
        cols.pack_start(devices_card, True, True, 0)
        outer.pack_start(self.wrap_scroll(cols), True, True, 0)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.bluetooth_status = Gtk.Label(label="")
        self.bluetooth_status.get_style_context().add_class("status")
        self.bluetooth_status.set_hexpand(True)
        self.bluetooth_status.set_halign(Gtk.Align.START)
        foot.pack_start(self.bluetooth_status, True, True, 0)
        outer.pack_start(foot, False, False, 0)
        self.connect("destroy", lambda *_: self._bt_cleanup_agent())
        return outer

    def open_bluetooth_manager(self):
        try:
            subprocess.Popen(
                [os.path.join(HOME, ".local/bin/blueman-manager")],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except Exception as exc:
            self.pulse_status(self.bluetooth_status, f"Could not start Bluetooth Manager: {exc}", "err")

    def refresh_bluetooth(self, message=None, kind=None):
        info, error = bluetooth_status()
        if not info:
            self.bt_alias_label.set_text("No Bluetooth controller found")
            self.bluetooth_entries = []
            self.clear_box(self.bt_devices_box)
            missing = Gtk.Label(label="Bluetooth service or adapter is unavailable.")
            missing.get_style_context().add_class("muted")
            missing.set_halign(Gtk.Align.START)
            self.bt_devices_box.pack_start(missing, False, False, 0)
            self.bt_devices_box.show_all()
            self.bt_controller_note.set_text(error or "")
            self.pulse_status(self.bluetooth_status, error or "Bluetooth unavailable.", "err")
            return
        self._bt_guard = True
        self.bt_alias_label.set_text(info.get("Alias") or info.get("Name") or "Bluetooth controller")
        self.bt_power_switch.set_active(info.get("Powered", "no") == "yes")
        self.bt_discoverable_switch.set_active(info.get("Discoverable", "no") == "yes")
        self.bt_pairable_switch.set_active(info.get("Pairable", "no") == "yes")
        self._bt_guard = False
        timeout = info.get("DiscoverableTimeout", "—")
        try:
            timeout_text = f"{int(timeout)}s"
        except (TypeError, ValueError):
            timeout_text = str(timeout)
        self.bt_controller_note.set_text(
            f"Blueman backend · {info.get('Address', '')} · discoverable timeout {timeout_text}"
        )
        devices = bluetooth_devices()
        self.bluetooth_entries = devices
        self.clear_box(self.bt_devices_box)
        if not devices:
            empty = Gtk.Label(
                label="Searching for nearby devices…" if getattr(self, "_bt_scanning", False)
                else "No devices found. Use Scan to discover nearby devices."
            )
            empty.get_style_context().add_class("muted")
            empty.set_halign(Gtk.Align.START)
            self.bt_devices_box.pack_start(empty, False, False, 0)
        for dev in devices:
            states = []
            if dev["connected"]:
                states.append("connected")
            if dev["paired"]:
                states.append("paired")
            if dev["trusted"]:
                states.append("trusted")
            kind_text = " · LE random" if dev.get("address_type") == "random" else ""
            subtitle = f"{dev['mac']}{kind_text} · " + (", ".join(states) if states else "not paired")
            actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            if not dev["paired"]:
                pair = Gtk.Button(label="Pair")
                pair.get_style_context().add_class("secondary-button")
                pair.set_relief(Gtk.ReliefStyle.NONE)
                pair.connect("clicked", lambda _b, dev=dev: self.on_bt_device("pair", dev))
                actions.pack_start(pair, False, False, 0)
            if dev["connected"]:
                disconnect = Gtk.Button(label="Disconnect")
                disconnect.get_style_context().add_class("secondary-button")
                disconnect.set_relief(Gtk.ReliefStyle.NONE)
                disconnect.connect("clicked", lambda _b, dev=dev: self.on_bt_device("disconnect", dev))
                actions.pack_start(disconnect, False, False, 0)
            else:
                connect = Gtk.Button(label="Connect")
                connect.get_style_context().add_class("primary-button")
                connect.set_relief(Gtk.ReliefStyle.NONE)
                connect.connect("clicked", lambda _b, dev=dev: self.on_bt_device("connect", dev))
                actions.pack_start(connect, False, False, 0)
            row = self.make_list_row(dev["name"], subtitle, actions)
            self.bt_devices_box.pack_start(row, False, False, 0)
        self.bt_devices_box.show_all()
        self.bt_devices_box.set_sensitive(not getattr(self, "_bt_pairing", False))
        if message is not None:
            self.pulse_status(self.bluetooth_status, message, kind)
        elif getattr(self, "_bt_scanning", False):
            self.pulse_status(self.bluetooth_status, f"Scanning for Bluetooth devices… {len(devices)} found.", "normal")
        else:
            self.pulse_status(self.bluetooth_status, f"{len(devices)} device(s) known to Blueman.", "ok")

    def on_bt_toggle(self, setting, state):
        if getattr(self, "_bt_guard", False):
            return False
        prop = {"power": "Powered", "discoverable": "Discoverable", "pairable": "Pairable"}.get(setting)
        if not prop:
            return True
        try:
            manager_cls = blueman_backend()[0]
            manager_cls().get_adapter().set(prop, bool(state))
        except Exception as exc:
            self.pulse_status(self.bluetooth_status, f"Bluetooth {setting} failed: {exc}", "err")
            return True

        def verify():
            info, _error = bluetooth_status()
            actual = info.get(prop) == "yes"
            self.refresh_bluetooth(
                f"Bluetooth {setting} {'on' if actual else 'off'}.",
                "ok" if actual == bool(state) else "err",
            )
            return False

        GLib.timeout_add(350, verify)
        return False

    def on_bt_scan(self, _button):
        if getattr(self, "_bt_pairing", False):
            self.pulse_status(self.bluetooth_status, "Wait for pairing to finish before scanning.", "normal")
            return
        if getattr(self, "_bt_scanning", False):
            self._stop_bt_scan(user=True)
            return
        try:
            manager_cls = blueman_backend()[0]
            adapter = manager_cls().get_adapter()
            self._bt_scanning = True
            self.bt_scan_button.set_label("Stop scanning")
            self.pulse_status(self.bluetooth_status, "Scanning for Bluetooth devices…", "normal")
            adapter.start_discovery(error_handler=self._on_bt_scan_error)
        except Exception as exc:
            self._bt_scanning = False
            self.bt_scan_button.set_label(f"Scan for devices ({BT_SCAN_SECONDS}s)")
            self.pulse_status(self.bluetooth_status, f"Bluetooth scan failed: {exc}", "err")
            return
        self._bt_scan_poll_id = GLib.timeout_add(600, self._bt_scan_poll)
        self._bt_scan_stop_id = GLib.timeout_add_seconds(BT_SCAN_SECONDS, self._bt_scan_timeout)

    def _bt_scan_poll(self):
        if not getattr(self, "_bt_scanning", False):
            return False
        self.refresh_bluetooth("Scanning for Bluetooth devices…", "normal")
        return True

    def _bt_scan_timeout(self):
        self._bt_scan_stop_id = None
        self._stop_bt_scan(user=False)
        return False

    def _on_bt_scan_error(self, exc):
        GLib.idle_add(self._finish_bt_scan_error, str(exc))
        return False

    def _finish_bt_scan_error(self, text):
        self._bt_scanning = False
        for attr in ("_bt_scan_poll_id", "_bt_scan_stop_id"):
            source_id = getattr(self, attr, None)
            if source_id is not None:
                GLib.source_remove(source_id)
                setattr(self, attr, None)
        self.bt_scan_button.set_label(f"Scan for devices ({BT_SCAN_SECONDS}s)")
        self.bt_scan_button.set_sensitive(not getattr(self, "_bt_pairing", False))
        self.refresh_bluetooth(f"Bluetooth scan failed: {text}", "err")
        return False

    def _stop_bt_scan(self, user=False):
        if not getattr(self, "_bt_scanning", False):
            return
        self._bt_scanning = False
        for attr in ("_bt_scan_poll_id", "_bt_scan_stop_id"):
            source_id = getattr(self, attr, None)
            if source_id is not None:
                try:
                    GLib.source_remove(source_id)
                except Exception:
                    pass
                setattr(self, attr, None)
        try:
            manager_cls = blueman_backend()[0]
            manager_cls().get_adapter().stop_discovery()
        except Exception:
            pass
        self.bt_scan_button.set_label(f"Scan for devices ({BT_SCAN_SECONDS}s)")
        self.bt_scan_button.set_sensitive(not getattr(self, "_bt_pairing", False))
        self.refresh_bluetooth("Bluetooth scan stopped." if user else "Bluetooth scan finished.", "ok")

    def _bluetooth_pair_error(self, output):
        clean = re.sub(r"\x1b\[[0-9;]*m", "", output or "")
        if "AuthenticationTimeout" in clean:
            return "Pairing timed out — put the device in pairing mode, keep it nearby, and confirm on it"
        if "AuthenticationCanceled" in clean or "AuthenticationRejected" in clean:
            return "The device rejected or cancelled the pairing request"
        if "AuthenticationFailed" in clean:
            return "Authentication failed — remove the old pairing on the device and retry"
        if "No agent" in clean or "Agent" in clean:
            return "Bluetooth pairing agent was unavailable"
        if "not available" in clean.lower():
            return "Device is no longer in range — scan again"
        lines = [line.strip() for line in clean.splitlines() if line.strip()]
        return lines[-1][:160] if lines else "pairing failed"

    def on_bt_device(self, action, dev):
        name = dev.get("name") or dev.get("mac") or "device"
        if action == "pair":
            self.on_bt_pair(dev)
            return
        if getattr(self, "_bt_scanning", False):
            self._stop_bt_scan(user=True)
        try:
            device_cls = blueman_backend()[2]
            device = device_cls(obj_path=dev["path"])
        except Exception as exc:
            self.pulse_status(self.bluetooth_status, f"Bluetooth {action} failed: {exc}", "err")
            return
        self.pulse_status(self.bluetooth_status, f"Bluetooth {action}: {name}…", "normal")

        def reply(*_args):
            GLib.idle_add(self._finish_bt_device_action, action, name, True, "")

        def error(exc):
            GLib.idle_add(self._finish_bt_device_action, action, name, False, str(exc))

        try:
            if action == "connect":
                device.connect(reply_handler=reply, error_handler=error)
            elif action == "disconnect":
                device.disconnect(reply_handler=reply, error_handler=error)
        except Exception as exc:
            self.pulse_status(self.bluetooth_status, f"Bluetooth {action} failed: {exc}", "err")

    def _finish_bt_device_action(self, action, label, ok, detail):
        if ok:
            self.refresh_bluetooth(f"Bluetooth {action} finished: {label}.", "ok")
        else:
            self.refresh_bluetooth(f"Bluetooth {action} failed: {detail or 'BlueZ error'}", "err")
        return False

    def _ensure_bt_agent(self):
        if getattr(self, "_bt_agent_conn", None) is not None:
            return True
        try:
            agent_manager_cls = blueman_backend()[3]
            conn = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            node = Gio.DBusNodeInfo.new_for_xml(BLUETOOTH_AGENT_XML)
            iface = node.lookup_interface("org.bluez.Agent1")
            reg_id = conn.register_object(self.BT_AGENT_PATH, iface, self._bt_agent_call, None, None)
            self._bt_agent_conn = conn
            self._bt_agent_reg_id = reg_id
            agent_manager_cls().register_agent(self.BT_AGENT_PATH, "NoInputNoOutput", default=True)
            return True
        except Exception as exc:
            self._bt_cleanup_agent()
            self.pulse_status(self.bluetooth_status, f"Bluetooth pairing agent failed: {exc}", "err")
            return False

    def _bt_agent_call(self, _connection, _sender, _path, _iface, method, _params, invocation):
        try:
            if method == "RequestPinCode":
                invocation.return_value(GLib.Variant("(s)", ("0000",)))
            elif method == "RequestPasskey":
                invocation.return_value(GLib.Variant("(u)", (0,)))
            elif method in (
                "Release", "DisplayPinCode", "DisplayPasskey", "RequestConfirmation",
                "RequestAuthorization", "AuthorizeService", "Cancel",
            ):
                invocation.return_value(None)
            else:
                invocation.return_dbus_error("org.bluez.Error.NotSupported", f"Unsupported agent method {method}")
        except Exception:
            invocation.return_value(None)

    def _bt_cleanup_agent(self):
        conn = getattr(self, "_bt_agent_conn", None)
        if conn is None:
            return
        try:
            conn.call_sync(
                "org.bluez", "/org/bluez", "org.bluez.AgentManager1", "UnregisterAgent",
                GLib.Variant("(o)", (self.BT_AGENT_PATH,)), None, Gio.DBusCallFlags.NONE, 1200, None,
            )
        except Exception:
            pass
        reg_id = getattr(self, "_bt_agent_reg_id", None)
        if reg_id is not None:
            try:
                conn.unregister_object(reg_id)
            except Exception:
                pass
        self._bt_agent_conn = None
        self._bt_agent_reg_id = None

    def on_bt_pair(self, dev):
        name = dev.get("name") or dev.get("mac") or "device"
        if getattr(self, "_bt_pairing", False):
            self.pulse_status(self.bluetooth_status, "Pairing is already in progress.", "normal")
            return
        if getattr(self, "_bt_scanning", False):
            self._stop_bt_scan(user=True)
        try:
            device_cls = blueman_backend()[2]
            device = device_cls(obj_path=dev["path"])
        except Exception as exc:
            self.pulse_status(self.bluetooth_status, f"Pairing failed: {exc}", "err")
            return
        if not self._ensure_bt_agent():
            return
        token = object()
        self._bt_pair_token = token
        self._bt_pairing = True
        self._bt_pair_name = name
        self._bt_pair_path = dev["path"]
        self.bt_cancel_button.set_visible(True)
        self.bt_scan_button.set_sensitive(False)
        self.bt_devices_box.set_sensitive(False)
        self.pulse_status(
            self.bluetooth_status,
            f"Pairing with {name}… confirm the request on the device if prompted.",
            "normal",
        )
        self._bt_pair_timeout_id = GLib.timeout_add_seconds(35, self._bt_pair_timeout, token)

        def reply(*_args):
            GLib.idle_add(self._finish_bt_pair, token, True, "")

        def error(exc):
            GLib.idle_add(self._finish_bt_pair, token, False, str(exc))

        try:
            device.pair(reply_handler=reply, error_handler=error)
        except Exception as exc:
            self._finish_bt_pair(token, False, str(exc))

    def _bt_cancel_pairing_backend(self):
        path = getattr(self, "_bt_pair_path", "")
        if not path:
            return
        try:
            conn = getattr(self, "_bt_agent_conn", None) or Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            conn.call_sync(
                "org.bluez", path, "org.bluez.Device1", "CancelPairing",
                None, None, Gio.DBusCallFlags.NONE, 2500, None,
            )
        except Exception:
            pass

    def _bt_pair_timeout(self, token):
        if token is not getattr(self, "_bt_pair_token", None):
            return False
        self._bt_pair_timeout_id = None
        self._bt_cancel_pairing_backend()
        self._finish_bt_pair(token, False, "org.bluez.Error.AuthenticationTimeout")
        return False

    def on_bt_cancel_pair(self, _button):
        if not getattr(self, "_bt_pairing", False):
            return
        token = getattr(self, "_bt_pair_token", None)
        self._bt_cancel_pairing_backend()
        self._finish_bt_pair(token, False, "", cancelled=True)

    def _finish_bt_pair(self, token, success, error_text, cancelled=False):
        if token is not getattr(self, "_bt_pair_token", None):
            return False
        self._bt_pair_token = None
        timeout_id = getattr(self, "_bt_pair_timeout_id", None)
        if timeout_id is not None:
            try:
                GLib.source_remove(timeout_id)
            except Exception:
                pass
            self._bt_pair_timeout_id = None
        name = getattr(self, "_bt_pair_name", "device")
        path = getattr(self, "_bt_pair_path", "")
        self._bt_pairing = False
        self._bt_pair_name = ""
        self._bt_pair_path = ""
        self.bt_cancel_button.set_visible(False)
        self.bt_scan_button.set_sensitive(not getattr(self, "_bt_scanning", False))
        self.bt_devices_box.set_sensitive(True)
        if cancelled:
            self.refresh_bluetooth("Bluetooth pairing cancelled.", "normal")
        elif success:
            try:
                device_cls = blueman_backend()[2]
                device_cls(obj_path=path).set("Trusted", True)
            except Exception:
                pass
            self.refresh_bluetooth(f"Paired with {name}.", "ok")
        else:
            self.refresh_bluetooth(f"Pairing {name} failed: {self._bluetooth_pair_error(error_text)}.", "err")
        return False

    # ── performance page ──────────────────────────────────────────────────
    def build_performance_page(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.get_style_context().add_class("page-body")
        cols = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        cols.set_vexpand(True)

        info_card = self.make_card("SYSTEM PERFORMANCE")
        info_grid = Gtk.Grid()
        info_grid.set_column_spacing(14)
        info_grid.set_row_spacing(8)
        self.perf_labels = {}
        keys = ["CPU", "Threads", "Governor", "Temperature", "Load average", "Memory"]
        for row, key in enumerate(keys):
            label = Gtk.Label(label=key)
            label.get_style_context().add_class("muted")
            label.set_halign(Gtk.Align.START)
            value = Gtk.Label(label="—")
            value.set_halign(Gtk.Align.START)
            value.set_hexpand(True)
            value.set_line_wrap(True)
            info_grid.attach(label, 0, row, 1, 1)
            info_grid.attach(value, 1, row, 1, 1)
            self.perf_labels[key] = value
        info_card.pack_start(info_grid, False, False, 0)

        ctrl_card = self.make_card("PERFORMANCE CONTROLS")
        grid = Gtk.Grid()
        grid.set_column_spacing(12)
        grid.set_row_spacing(10)
        grid.set_hexpand(True)
        self.perf_gov_combo = Gtk.ComboBoxText()
        self.perf_gov_combo.set_hexpand(True)
        self.grid_row(grid, 0, "CPU governor", self.perf_gov_combo)
        self.perf_platform_combo = Gtk.ComboBoxText()
        self.perf_platform_combo.set_hexpand(True)
        self.grid_row(grid, 1, "Platform profile", self.perf_platform_combo)
        ctrl_card.pack_start(grid, False, False, 0)
        note = Gtk.Label(
            label="Changing CPU governor or platform profile needs administrator authentication (pkexec). "
            "The choice is applied to every CPU core and affects battery life, heat and fan noise."
        )
        note.get_style_context().add_class("muted")
        note.set_line_wrap(True)
        note.set_halign(Gtk.Align.START)
        ctrl_card.pack_start(note, False, False, 0)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        apply = Gtk.Button(label="Apply performance profile")
        apply.get_style_context().add_class("primary-button")
        apply.set_relief(Gtk.ReliefStyle.NONE)
        apply.connect("clicked", self.on_apply_performance)
        buttons.pack_start(apply, False, False, 0)
        refresh = Gtk.Button(label="Refresh")
        refresh.get_style_context().add_class("secondary-button")
        refresh.set_relief(Gtk.ReliefStyle.NONE)
        refresh.connect("clicked", lambda _b: self.refresh_performance())
        buttons.pack_start(refresh, False, False, 0)
        ctrl_card.pack_start(buttons, False, False, 2)

        cols.pack_start(info_card, True, True, 0)
        cols.pack_start(ctrl_card, True, True, 0)
        outer.pack_start(self.wrap_scroll(cols), True, True, 0)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.performance_status = Gtk.Label(label="")
        self.performance_status.get_style_context().add_class("status")
        self.performance_status.set_hexpand(True)
        self.performance_status.set_halign(Gtk.Align.START)
        foot.pack_start(self.performance_status, True, True, 0)
        outer.pack_start(foot, False, False, 0)
        return outer

    def refresh_performance(self, message=None, kind=None):
        info = system_summary()
        current, available = cpu_governor_status()
        temp = cpu_temperature()
        used, total = memory_usage()
        self.perf_labels["CPU"].set_text(info.get("cpu", "Unknown"))
        self.perf_labels["Threads"].set_text(str(info.get("cores", "—")))
        self.perf_labels["Governor"].set_text(current or "Unavailable (no cpufreq)")
        self.perf_labels["Temperature"].set_text(f"{temp:.1f} °C" if temp is not None else "Unavailable")
        self.perf_labels["Load average"].set_text(info.get("load", "—"))
        self.perf_labels["Memory"].set_text(info.get("memory", "—"))
        self.perf_gov_combo.remove_all()
        for gov in available:
            self.perf_gov_combo.append_text(gov)
        if current in available:
            self.perf_gov_combo.set_active(available.index(current))
        elif available:
            self.perf_gov_combo.set_active(0)
        current_profile, profiles = platform_profile_status()
        self.perf_platform_combo.remove_all()
        if profiles:
            for profile in profiles:
                self.perf_platform_combo.append_text(profile)
            if current_profile in profiles:
                self.perf_platform_combo.set_active(profiles.index(current_profile))
            self.perf_platform_combo.set_sensitive(True)
        else:
            self.perf_platform_combo.append_text("Not supported by this hardware")
            self.perf_platform_combo.set_active(0)
            self.perf_platform_combo.set_sensitive(False)
        if message is not None:
            self.pulse_status(self.performance_status, message, kind)
        else:
            self.pulse_status(
                self.performance_status,
                f"Current governor: {current or 'unknown'}; platform profile: {current_profile or 'not available'}.",
                "ok",
            )

    def on_apply_performance(self, _button):
        governor = self.perf_gov_combo.get_active_text() or ""
        current_governor, _available = cpu_governor_status()
        current_profile, _profiles = platform_profile_status()
        changes = []
        if governor and governor != current_governor:
            ok, detail = apply_cpu_governor(governor)
            if not ok:
                self.pulse_status(self.performance_status, f"CPU governor: {detail}", "err")
                return
            changes.append(f"CPU governor → {governor}")
        if self.perf_platform_combo.get_sensitive():
            profile = self.perf_platform_combo.get_active_text() or ""
            if profile and profile != current_profile:
                ok, detail = apply_sysfs_values(["/sys/firmware/acpi/platform_profile"], profile)
                if not ok:
                    self.pulse_status(self.performance_status, f"Platform profile: {detail}", "err")
                    return
                changes.append(f"platform profile → {profile}")
        if not changes:
            self.pulse_status(self.performance_status, "No performance controls are available.", "err")
            return
        self.refresh_performance("Applied: " + "; ".join(changes), "ok")

    # ── system page ───────────────────────────────────────────────────────
    def build_system_page(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.get_style_context().add_class("page-body")
        cols = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        cols.set_vexpand(True)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        info_card = self.make_card("SYSTEM INFORMATION")
        info_grid = Gtk.Grid()
        info_grid.set_column_spacing(14)
        info_grid.set_row_spacing(8)
        self.system_labels = {}
        for row, key in enumerate(("Distribution", "Hostname", "Kernel", "Uptime", "CPU", "Memory", "Load average", "Niri")):
            label = Gtk.Label(label=key)
            label.get_style_context().add_class("muted")
            label.set_halign(Gtk.Align.START)
            value = Gtk.Label(label="—")
            value.set_halign(Gtk.Align.START)
            value.set_hexpand(True)
            value.set_line_wrap(True)
            info_grid.attach(label, 0, row, 1, 1)
            info_grid.attach(value, 1, row, 1, 1)
            self.system_labels[key] = value
        info_card.pack_start(info_grid, False, False, 0)
        left.pack_start(info_card, False, False, 0)

        actions_card = self.make_card("SYSTEM MANAGER")
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        monitor = Gtk.Button(label="Open system monitor")
        monitor.get_style_context().add_class("primary-button")
        monitor.set_relief(Gtk.ReliefStyle.NONE)
        monitor.connect("clicked", self.on_open_system_monitor)
        actions.pack_start(monitor, False, False, 0)
        logs = Gtk.Button(label="Open live logs")
        logs.get_style_context().add_class("secondary-button")
        logs.set_relief(Gtk.ReliefStyle.NONE)
        logs.connect("clicked", self.on_open_system_logs)
        actions.pack_start(logs, False, False, 0)
        refresh = Gtk.Button(label="Refresh")
        refresh.get_style_context().add_class("secondary-button")
        refresh.set_relief(Gtk.ReliefStyle.NONE)
        refresh.connect("clicked", lambda _b: self.refresh_system())
        actions.pack_end(refresh, False, False, 0)
        actions_card.pack_start(actions, False, False, 2)
        actions_note = Gtk.Label(label="Monitor processes, services and logs. User service actions below operate on systemd --user units.")
        actions_note.get_style_context().add_class("muted")
        actions_note.set_line_wrap(True)
        actions_note.set_halign(Gtk.Align.START)
        actions_card.pack_start(actions_note, False, False, 0)
        left.pack_start(actions_card, False, False, 0)

        services_card = self.make_card("USER SERVICES")
        search_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.services_search = Gtk.Entry()
        self.services_search.set_placeholder_text("Filter running user services…")
        self.services_search.set_hexpand(True)
        self.services_search.connect("changed", lambda _e: self.refresh_services_list())
        search_row.pack_start(self.services_search, True, True, 0)
        services_card.pack_start(search_row, False, False, 0)
        self.services_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        services_card.pack_start(self.make_list_scroll(self.services_box, 230), True, True, 0)
        cols.pack_start(left, True, True, 0)
        cols.pack_start(services_card, True, True, 0)
        outer.pack_start(self.wrap_scroll(cols), True, True, 0)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.system_status = Gtk.Label(label="")
        self.system_status.get_style_context().add_class("status")
        self.system_status.set_hexpand(True)
        self.system_status.set_halign(Gtk.Align.START)
        foot.pack_start(self.system_status, True, True, 0)
        outer.pack_start(foot, False, False, 0)
        return outer

    def refresh_system(self, message=None, kind=None):
        summary = system_summary()
        niri_version = "—"
        proc = run(["niri", "--version"], timeout=3)
        if proc.returncode == 0:
            niri_version = proc.stdout.strip().splitlines()[0] if proc.stdout.strip() else "—"
        mapping = {
            "Distribution": summary.get("distro", "—"),
            "Hostname": summary.get("hostname", "—"),
            "Kernel": summary.get("kernel", "—"),
            "Uptime": summary.get("uptime", "—"),
            "CPU": summary.get("cpu", "—"),
            "Memory": summary.get("memory", "—"),
            "Load average": summary.get("load", "—"),
            "Niri": niri_version,
        }
        for key, value in mapping.items():
            label = self.system_labels.get(key)
            if label is not None:
                label.set_text(str(value))
        self.user_services_cache = user_services()
        self.refresh_services_list()
        if message is not None:
            self.pulse_status(self.system_status, message, kind)
        else:
            self.pulse_status(self.system_status, f"{len(self.user_services_cache)} running user service(s).", "ok")

    def refresh_services_list(self):
        if not hasattr(self, "services_box"):
            return
        self.clear_box(self.services_box)
        services = getattr(self, "user_services_cache", [])
        query = self.services_search.get_text().strip().lower() if hasattr(self, "services_search") else ""
        if query:
            services = [s for s in services if query in s["unit"].lower() or query in s.get("description", "").lower()]
        if not services:
            label = Gtk.Label(label="No matching running user services.")
            label.get_style_context().add_class("muted")
            label.set_halign(Gtk.Align.START)
            self.services_box.pack_start(label, False, False, 0)
            self.services_box.show_all()
            return
        for service in services[:80]:
            actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            restart = Gtk.Button(label="Restart")
            restart.get_style_context().add_class("secondary-button")
            restart.set_relief(Gtk.ReliefStyle.NONE)
            restart.connect("clicked", lambda _b, unit=service["unit"]: self.restart_user_service(unit))
            actions.pack_start(restart, False, False, 0)
            stop = Gtk.Button(label="Stop")
            stop.get_style_context().add_class("secondary-button")
            stop.set_relief(Gtk.ReliefStyle.NONE)
            stop.connect("clicked", lambda _b, unit=service["unit"], desc=service.get("description", ""): self.confirm_stop_user_service(unit, desc))
            actions.pack_start(stop, False, False, 0)
            row = self.make_list_row(service["unit"], service.get("description", ""), actions)
            self.services_box.pack_start(row, False, False, 0)
        self.services_box.show_all()

    def restart_user_service(self, unit):
        proc = run(["systemctl", "--user", "restart", unit], timeout=25)
        if proc.returncode == 0:
            self.refresh_system(f"Restarted {unit}.", "ok")
        else:
            self.pulse_status(self.system_status, (proc.stderr or proc.stdout or f"Could not restart {unit}").strip()[:180], "err")

    def confirm_stop_user_service(self, unit, description):
        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.YES_NO,
            text=f"Stop {unit}?",
        )
        dialog.format_secondary_text(description or "The service stays stopped until started manually or next login.")
        def on_response(dlg, response):
            dlg.destroy()
            if response != Gtk.ResponseType.YES:
                return
            proc = run(["systemctl", "--user", "stop", unit], timeout=25)
            if proc.returncode == 0:
                self.refresh_system(f"Stopped {unit}.", "ok")
            else:
                self.pulse_status(self.system_status, (proc.stderr or proc.stdout or f"Could not stop {unit}").strip()[:180], "err")
        dialog.connect("response", on_response)
        dialog.show_all()

    def on_open_system_monitor(self, _button):
        command = None
        for candidate in ("plasma-systemmonitor", "missioncenter", "gnome-system-monitor"):
            if shutil.which(candidate):
                command = [candidate]
                break
        if command is None and shutil.which("kitty") and shutil.which("htop"):
            command = ["kitty", "--title", "System Monitor", "htop"]
        if command is None:
            self.pulse_status(self.system_status, "No system monitor found. Install plasma-systemmonitor or htop.", "err")
            return
        try:
            subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            self.pulse_status(self.system_status, f"Opened {' '.join(command)}.", "ok")
        except Exception as exc:
            self.pulse_status(self.system_status, f"Could not open monitor: {exc}", "err")

    def on_open_system_logs(self, _button):
        if not shutil.which("kitty"):
            self.pulse_status(self.system_status, "Kitty terminal is required for live logs.", "err")
            return
        try:
            subprocess.Popen(
                ["kitty", "--title", "System Logs", "journalctl", "-f"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self.pulse_status(self.system_status, "Opened live journal logs in kitty.", "ok")
        except Exception as exc:
            self.pulse_status(self.system_status, f"Could not open logs: {exc}", "err")

    # ── apps page ─────────────────────────────────────────────────────────
    def build_apps_page(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.get_style_context().add_class("page-body")
        cols = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        cols.set_vexpand(True)

        defaults_card = self.make_card("DEFAULT APPLICATIONS")
        grid = Gtk.Grid()
        grid.set_column_spacing(12)
        grid.set_row_spacing(8)
        self.default_app_combos = {}
        for row, (label, mime) in enumerate(DEFAULT_APP_TYPES):
            combo = Gtk.ComboBoxText()
            combo.set_hexpand(True)
            self.grid_row(grid, row, label, combo)
            self.default_app_combos[mime] = combo
        defaults_card.pack_start(grid, False, False, 0)
        apply = Gtk.Button(label="Apply default applications")
        apply.get_style_context().add_class("primary-button")
        apply.set_relief(Gtk.ReliefStyle.NONE)
        apply.connect("clicked", self.on_apply_default_apps)
        defaults_card.pack_start(apply, False, False, 2)

        apps_card = self.make_card("INSTALLED APPLICATIONS")
        search_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.apps_search = Gtk.Entry()
        self.apps_search.set_placeholder_text("Search installed applications…")
        self.apps_search.set_hexpand(True)
        self.apps_search.connect("changed", lambda _e: self.refresh_apps_list())
        search_row.pack_start(self.apps_search, True, True, 0)
        apps_card.pack_start(search_row, False, False, 0)
        self.apps_count_label = Gtk.Label(label="")
        self.apps_count_label.get_style_context().add_class("muted")
        self.apps_count_label.set_halign(Gtk.Align.START)
        apps_card.pack_start(self.apps_count_label, False, False, 0)
        self.apps_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        apps_card.pack_start(self.make_list_scroll(self.apps_box, 300), True, True, 0)
        refresh = Gtk.Button(label="Reload application list")
        refresh.get_style_context().add_class("secondary-button")
        refresh.set_relief(Gtk.ReliefStyle.NONE)
        refresh.connect("clicked", lambda _b: self.refresh_apps_page())
        apps_card.pack_start(refresh, False, False, 2)

        cols.pack_start(defaults_card, True, True, 0)
        cols.pack_start(apps_card, True, True, 0)
        outer.pack_start(self.wrap_scroll(cols), True, True, 0)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.apps_status = Gtk.Label(label="")
        self.apps_status.get_style_context().add_class("status")
        self.apps_status.set_hexpand(True)
        self.apps_status.set_halign(Gtk.Align.START)
        foot.pack_start(self.apps_status, True, True, 0)
        outer.pack_start(foot, False, False, 0)
        return outer

    def refresh_apps_page(self, message=None, kind=None):
        self.desktop_apps = scan_desktop_apps()
        for mime, combo in self.default_app_combos.items():
            current = xdg_default_for(mime)
            self.fill_app_combo(combo, current)
        self.refresh_apps_list()
        if message is not None:
            self.pulse_status(self.apps_status, message, kind)
        else:
            self.pulse_status(self.apps_status, f"{len(self.desktop_apps)} visible applications found.", "ok")

    def refresh_apps_list(self):
        if not hasattr(self, "apps_box"):
            return
        self.clear_box(self.apps_box)
        query = self.apps_search.get_text().strip().lower() if hasattr(self, "apps_search") else ""
        apps = self.desktop_apps
        if query:
            apps = [
                app for app in apps
                if query in app["name"].lower()
                or query in app["comment"].lower()
                or query in app["id"].lower()
            ]
        shown = apps[:120]
        self.apps_count_label.set_text(f"{len(apps)} matching application(s) · showing {len(shown)}")
        if not shown:
            label = Gtk.Label(label="No applications match this search.")
            label.get_style_context().add_class("muted")
            label.set_halign(Gtk.Align.START)
            self.apps_box.pack_start(label, False, False, 0)
            self.apps_box.show_all()
            return
        for app in shown:
            launch = Gtk.Button(label="Open")
            launch.get_style_context().add_class("secondary-button")
            launch.set_relief(Gtk.ReliefStyle.NONE)
            launch.connect("clicked", lambda _b, a=app: self.on_launch_app(a))
            subtitle = app["comment"] or app["id"]
            row = self.make_list_row(app["name"], subtitle, launch)
            self.apps_box.pack_start(row, False, False, 0)
        self.apps_box.show_all()

    def on_launch_app(self, app):
        if launch_desktop_app(app):
            self.pulse_status(self.apps_status, f"Launched {app['name']}.", "ok")
        else:
            self.pulse_status(self.apps_status, f"Could not launch {app['name']}.", "err")

    def on_apply_default_apps(self, _button):
        errors = []
        applied = 0
        for mime, combo in self.default_app_combos.items():
            desktop_id = combo.get_active_id() or ""
            if not desktop_id:
                continue
            ok, detail = set_xdg_default(mime, desktop_id)
            if ok:
                applied += 1
            else:
                errors.append(f"{mime}: {detail}")
        if errors:
            self.pulse_status(self.apps_status, "Some defaults failed: " + "; ".join(errors)[:180], "err")
        else:
            self.pulse_status(self.apps_status, f"Applied {applied} default application(s).", "ok")

    # ── startup apps page ─────────────────────────────────────────────────
    def build_startup_page(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.get_style_context().add_class("page-body")
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_vexpand(True)

        autostart_card = self.make_card("XDG AUTOSTART APPLICATIONS")
        self.startup_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        autostart_card.pack_start(self.make_list_scroll(self.startup_box, 290), True, True, 0)
        add_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.startup_add_combo = Gtk.ComboBoxText()
        self.startup_add_combo.set_hexpand(True)
        add_row.pack_start(self.startup_add_combo, True, True, 0)
        add = Gtk.Button(label="Add to startup")
        add.get_style_context().add_class("primary-button")
        add.set_relief(Gtk.ReliefStyle.NONE)
        add.connect("clicked", self.on_add_startup)
        add_row.pack_end(add, False, False, 0)
        autostart_card.pack_start(add_row, False, False, 0)
        content.pack_start(autostart_card, False, False, 0)

        niri_card = self.make_card("NIRI STARTUP COMMANDS")
        self.niri_startup_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        niri_card.pack_start(self.make_list_scroll(self.niri_startup_box, 140), False, False, 0)
        niri_note = Gtk.Label(label="Configured in ~/.config/niri/config.kdl with spawn-at-startup / spawn-sh-at-startup.")
        niri_note.get_style_context().add_class("muted")
        niri_note.set_line_wrap(True)
        niri_note.set_halign(Gtk.Align.START)
        niri_card.pack_start(niri_note, False, False, 0)
        content.pack_start(niri_card, False, False, 0)

        outer.pack_start(self.wrap_scroll(content), True, True, 0)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.startup_status = Gtk.Label(label="")
        self.startup_status.get_style_context().add_class("status")
        self.startup_status.set_hexpand(True)
        self.startup_status.set_halign(Gtk.Align.START)
        foot.pack_start(self.startup_status, True, True, 0)
        outer.pack_start(foot, False, False, 0)
        return outer

    def refresh_startup(self, message=None, kind=None):
        if not getattr(self, "desktop_apps", None):
            self.desktop_apps = scan_desktop_apps()
        self.autostart_entries = list_autostart_entries()
        self._startup_guard = True
        self.clear_box(self.startup_box)
        if not self.autostart_entries:
            label = Gtk.Label(label="No XDG autostart applications found.")
            label.get_style_context().add_class("muted")
            label.set_halign(Gtk.Align.START)
            self.startup_box.pack_start(label, False, False, 0)
        for entry in self.autostart_entries:
            toggle = self.make_switch(entry["enabled"])
            toggle.set_valign(Gtk.Align.CENTER)
            toggle.connect("state-set", lambda _s, state, e=entry: self.on_toggle_startup(e, state))
            subtitle = entry["comment"] or entry["exec"]
            row = self.make_list_row(entry["name"], subtitle, toggle)
            self.startup_box.pack_start(row, False, False, 0)
        self._startup_guard = False
        self.startup_box.show_all()
        self.startup_add_combo.remove_all()
        existing = {entry["id"] for entry in self.autostart_entries if entry.get("user_path")}
        for app in self.desktop_apps:
            if app["id"] in existing:
                continue
            self.startup_add_combo.append(app["id"], f"{app['name']} — {app['id']}")
        if self.desktop_apps:
            self.startup_add_combo.set_active(0)
        self.clear_box(self.niri_startup_box)
        for command in niri_startup_commands():
            label = Gtk.Label(label=command)
            label.get_style_context().add_class("row-sub")
            label.set_halign(Gtk.Align.START)
            label.set_line_wrap(True)
            label.set_max_width_chars(46)
            self.niri_startup_box.pack_start(label, False, False, 0)
        self.niri_startup_box.show_all()
        if message is not None:
            self.pulse_status(self.startup_status, message, kind)
        else:
            enabled = sum(1 for e in self.autostart_entries if e["enabled"])
            self.pulse_status(self.startup_status, f"{enabled} of {len(self.autostart_entries)} autostart app(s) enabled.", "ok")

    def on_toggle_startup(self, entry, state):
        if getattr(self, "_startup_guard", False):
            return False
        ok, detail = set_autostart_enabled(entry, state)
        if ok:
            message = f"{entry['name']} {'enabled' if state else 'disabled'} for next login."
            GLib.idle_add(lambda: (self.refresh_startup(message, "ok"), False)[1])
        else:
            self.pulse_status(self.startup_status, f"Could not update {entry['name']}: {detail}", "err")
            return True
        return False

    def on_add_startup(self, _button):
        app_id = self.startup_add_combo.get_active_id() or ""
        app = next((a for a in self.desktop_apps if a["id"] == app_id), None)
        if not app:
            self.pulse_status(self.startup_status, "Select an application to add.", "err")
            return
        ok, detail = add_autostart_app(app)
        if ok:
            self.refresh_startup(f"Added {app['name']} to ~/.config/autostart.", "ok")
        else:
            self.pulse_status(self.startup_status, f"Could not add {app['name']}: {detail}", "err")

    # ── email page ────────────────────────────────────────────────────────
    def build_email_page(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.get_style_context().add_class("page-body")
        cols = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        cols.set_vexpand(True)

        handler_card = self.make_card("DEFAULT MAIL HANDLER")
        grid = Gtk.Grid()
        grid.set_column_spacing(12)
        grid.set_row_spacing(8)
        self.email_combo = Gtk.ComboBoxText()
        self.email_combo.set_hexpand(True)
        self.grid_row(grid, 0, "mailto handler", self.email_combo)
        handler_card.pack_start(grid, False, False, 0)
        self.email_detected_label = Gtk.Label(label="")
        self.email_detected_label.get_style_context().add_class("muted")
        self.email_detected_label.set_halign(Gtk.Align.START)
        self.email_detected_label.set_line_wrap(True)
        handler_card.pack_start(self.email_detected_label, False, False, 0)
        handler_buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        refresh = Gtk.Button(label="Refresh")
        refresh.get_style_context().add_class("secondary-button")
        refresh.set_relief(Gtk.ReliefStyle.NONE)
        refresh.connect("clicked", lambda _b: self.refresh_email())
        handler_buttons.pack_start(refresh, False, False, 0)
        test = Gtk.Button(label="Test mailto handler")
        test.get_style_context().add_class("secondary-button")
        test.set_relief(Gtk.ReliefStyle.NONE)
        test.connect("clicked", self.on_test_email)
        handler_buttons.pack_end(test, False, False, 0)
        handler_card.pack_start(handler_buttons, False, False, 2)

        account_card = self.make_card("EMAIL ACCOUNT INTEGRATION")
        acct_grid = Gtk.Grid()
        acct_grid.set_column_spacing(12)
        acct_grid.set_row_spacing(8)
        self.email_address_entry = Gtk.Entry()
        self.email_address_entry.set_placeholder_text("you@example.com")
        self.email_address_entry.set_hexpand(True)
        self.grid_row(acct_grid, 0, "Email address", self.email_address_entry)
        self.email_git_check = Gtk.CheckButton(label="Also set as global Git user.email")
        acct_grid.attach(self.email_git_check, 1, 1, 1, 1)
        account_card.pack_start(acct_grid, False, False, 0)
        self.email_info_label = Gtk.Label(label="")
        self.email_info_label.get_style_context().add_class("muted")
        self.email_info_label.set_line_wrap(True)
        self.email_info_label.set_halign(Gtk.Align.START)
        account_card.pack_start(self.email_info_label, False, False, 0)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        apply = Gtk.Button(label="Apply email settings")
        apply.get_style_context().add_class("primary-button")
        apply.set_relief(Gtk.ReliefStyle.NONE)
        apply.connect("clicked", self.on_apply_email)
        buttons.pack_start(apply, False, False, 0)
        account_card.pack_start(buttons, False, False, 2)

        cols.pack_start(handler_card, True, True, 0)
        cols.pack_start(account_card, True, True, 0)
        outer.pack_start(self.wrap_scroll(cols), True, True, 0)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.email_status = Gtk.Label(label="")
        self.email_status.get_style_context().add_class("status")
        self.email_status.set_hexpand(True)
        self.email_status.set_halign(Gtk.Align.START)
        foot.pack_start(self.email_status, True, True, 0)
        outer.pack_start(foot, False, False, 0)
        return outer

    def refresh_email(self, message=None, kind=None):
        if not getattr(self, "desktop_apps", None):
            self.desktop_apps = scan_desktop_apps()
        mailto_apps = [a for a in self.desktop_apps if "x-scheme-handler/mailto" in a["mime"]]
        candidates = mailto_apps if mailto_apps else self.desktop_apps
        current = xdg_default_for("x-scheme-handler/mailto")
        self.fill_app_combo(self.email_combo, current, apps=candidates)
        if mailto_apps:
            names = ", ".join(a["name"] for a in mailto_apps[:8])
            self.email_detected_label.set_text(f"Installed mailto handlers: {names}")
        else:
            self.email_detected_label.set_text(
                "No installed app advertises x-scheme-handler/mailto. Install Thunderbird, Evolution or Geary to integrate an email client; all apps are listed as fallback."
            )
        config = load_json(EMAIL_CONFIG, {})
        git_current = git_email()
        address = config.get("address") or git_current or ""
        if not self.email_address_entry.get_text().strip():
            self.email_address_entry.set_text(address)
        self.email_git_check.set_active(bool(config.get("git_integration", False)))
        self.email_info_label.set_text(
            f"Current mailto handler: {current or 'none'}\nCurrent Git user.email: {git_current or 'not set'}\nSaved address: {config.get('address') or 'not set'}"
        )
        if message is not None:
            self.pulse_status(self.email_status, message, kind)
        else:
            self.pulse_status(self.email_status, "mailto and Git email integration status loaded.", "ok")

    def on_apply_email(self, _button):
        address = self.email_address_entry.get_text().strip()
        if address and "@" not in address:
            self.pulse_status(self.email_status, "Enter a valid email address (missing @).", "err")
            return
        desktop_id = self.email_combo.get_active_id() or ""
        messages = []
        if desktop_id:
            ok, detail = set_xdg_default("x-scheme-handler/mailto", desktop_id)
            if not ok:
                self.pulse_status(self.email_status, f"Mail handler failed: {detail}", "err")
                return
            messages.append("mailto handler set")
        config = {"address": address, "git_integration": bool(self.email_git_check.get_active())}
        try:
            write_json(EMAIL_CONFIG, config)
        except Exception as exc:
            self.pulse_status(self.email_status, f"Could not save email config: {exc}", "err")
            return
        if self.email_git_check.get_active():
            if not address:
                self.pulse_status(self.email_status, "Enter an email address before enabling Git sync.", "err")
                return
            proc = run(["git", "config", "--global", "user.email", address], timeout=5)
            if proc.returncode != 0:
                self.pulse_status(self.email_status, (proc.stderr or proc.stdout or "git config failed").strip(), "err")
                return
            messages.append("Git user.email updated")
        self.refresh_email("Email settings saved" + (": " + ", ".join(messages) if messages else "."), "ok")

    def on_test_email(self, _button):
        if not shutil.which("xdg-email"):
            self.pulse_status(self.email_status, "xdg-email is not installed.", "err")
            return
        try:
            proc = run(
                ["xdg-email", "--subject", "Niri Settings test", "--body", "Mailto handler integration test from Niri Settings."],
                timeout=8,
            )
        except Exception as exc:
            self.pulse_status(self.email_status, f"Could not open mail handler: {exc}", "err")
            return
        if proc.returncode == 0:
            self.pulse_status(self.email_status, "Opened compose window with the current mailto handler.", "ok")
        else:
            self.pulse_status(self.email_status, (proc.stderr or proc.stdout or "No mailto handler configured").strip()[:180], "err")

    # ── wallpaper page ─────────────────────────────────────────────────────
    def build_wallpaper_page(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.get_style_context().add_class("page-body")

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.wallpaper_status = Gtk.Label(label="Click a wallpaper to apply it everywhere.")
        self.wallpaper_status.get_style_context().add_class("status")
        self.wallpaper_status.set_halign(Gtk.Align.START)
        self.wallpaper_status.set_hexpand(True)
        bar.pack_start(self.wallpaper_status, True, True, 0)

        shuffle = Gtk.Button(label="Shuffle")
        shuffle.get_style_context().add_class("secondary-button")
        shuffle.set_relief(Gtk.ReliefStyle.NONE)
        shuffle.connect("clicked", self.on_shuffle_wallpaper)
        bar.pack_end(shuffle, False, False, 0)

        open_dir = Gtk.Button(label="Open folder")
        open_dir.get_style_context().add_class("secondary-button")
        open_dir.set_relief(Gtk.ReliefStyle.NONE)
        open_dir.connect("clicked", lambda _b: subprocess.Popen(["xdg-open", LIB_DIR]))
        bar.pack_end(open_dir, False, False, 0)

        refresh = Gtk.Button(label="Refresh")
        refresh.get_style_context().add_class("secondary-button")
        refresh.set_relief(Gtk.ReliefStyle.NONE)
        refresh.connect("clicked", lambda _b: self.refresh_wallpapers())
        bar.pack_end(refresh, False, False, 0)
        outer.pack_start(bar, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_hexpand(True)
        scroll.set_vexpand(True)
        self.wallpaper_flow = Gtk.FlowBox()
        self.wallpaper_flow.set_max_children_per_line(3)
        self.wallpaper_flow.set_min_children_per_line(2)
        self.wallpaper_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self.wallpaper_flow.set_homogeneous(True)
        self.wallpaper_flow.set_column_spacing(14)
        self.wallpaper_flow.set_row_spacing(14)
        self.wallpaper_flow.set_valign(Gtk.Align.START)
        self.wallpaper_flow.set_halign(Gtk.Align.FILL)
        self.wallpaper_flow.set_margin_top(4)
        self.wallpaper_flow.set_margin_bottom(10)
        scroll.add(self.wallpaper_flow)
        outer.pack_start(scroll, True, True, 0)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        foot_label = Gtk.Label(label="Wallpaper transition duration (seconds)")
        foot_label.get_style_context().add_class("muted")
        foot.pack_start(foot_label, False, False, 0)
        self.wallpaper_transition_spin = self.make_spin(0.3, 3.0, 0.1, 2, 1.35)
        self.wallpaper_transition_spin.set_hexpand(False)
        self.wallpaper_transition_spin.set_size_request(90, -1)
        foot.pack_start(self.wallpaper_transition_spin, False, False, 0)
        save_transition = Gtk.Button(label="Save transition")
        save_transition.get_style_context().add_class("secondary-button")
        save_transition.set_relief(Gtk.ReliefStyle.NONE)
        save_transition.connect("clicked", self.on_save_wallpaper_transition)
        foot.pack_end(save_transition, False, False, 0)
        outer.pack_start(foot, False, False, 0)

        self.refresh_wallpapers()
        return outer

    def refresh_wallpapers(self):
        self.wallpapers = scan_wallpapers()
        for child in self.wallpaper_flow.get_children():
            self.wallpaper_flow.remove(child)
        self.wallpaper_buttons = {}
        cards = []
        current = current_main_wallpaper()
        for entry in self.wallpapers:
            button = Gtk.Button()
            button.get_style_context().add_class("wallpaper-card")
            if os.path.realpath(entry["main"]) == current:
                button.get_style_context().add_class("selected")
            button.set_relief(Gtk.ReliefStyle.NONE)
            button.set_can_focus(True)

            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            image = Gtk.Image()
            try:
                pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                    entry["thumb"], 320, 180, False
                )
                image.set_from_pixbuf(pix)
            except Exception:
                image.set_from_icon_name("image-missing", Gtk.IconSize.DIALOG)
            image.set_size_request(320, 180)
            col.pack_start(image, False, False, 0)
            name = Gtk.Label(label=entry["name"])
            name.get_style_context().add_class("wallpaper-name")
            name.set_halign(Gtk.Align.START)
            col.pack_start(name, False, False, 0)
            sub = Gtk.Label(label=entry["sub"])
            sub.get_style_context().add_class("wallpaper-sub")
            sub.set_halign(Gtk.Align.START)
            col.pack_start(sub, False, False, 0)
            button.add(col)
            button.connect("clicked", lambda _b, e=entry: self.apply_wallpaper(e))
            self.wire_widget_feedback(button)
            self.wallpaper_flow.add(button)
            self.wallpaper_buttons[entry["id"]] = button
            cards.append(button)
        self.wallpaper_flow.show_all()
        for index, card in enumerate(cards):
            card.set_opacity(0.0)
            fade_in(card, duration=320, delay=index * 55, easing=ease_out_quint)

    def update_wallpaper_selection(self):
        current = current_main_wallpaper()
        for entry in self.wallpapers:
            button = self.wallpaper_buttons.get(entry["id"])
            if button is None:
                continue
            ctx = button.get_style_context()
            if os.path.realpath(entry["main"]) == current:
                ctx.add_class("selected")
            else:
                ctx.remove_class("selected")

    def set_wallpaper_status(self, text, kind="normal"):
        self.wallpaper_status.set_text(text)
        ctx = self.wallpaper_status.get_style_context()
        ctx.remove_class("ok")
        ctx.remove_class("err")
        if kind in ("ok", "err"):
            ctx.add_class(kind)
        self.wallpaper_status.set_opacity(0.35)
        fade_in(self.wallpaper_status, duration=220, from_opacity=0.35, easing=ease_out_quint)

    def apply_wallpaper(self, entry):
        if self.applying_wallpaper:
            return
        self.applying_wallpaper = True
        card = self.wallpaper_buttons.get(entry["id"])
        if card is not None:
            self.pulse_widget(card, 0.72, 240)
        self.set_wallpaper_status(f"Applying {entry['name']}…")
        for button in self.wallpaper_buttons.values():
            button.set_sensitive(False)
        threading.Thread(
            target=self._apply_wallpaper_worker, args=(entry,), daemon=True
        ).start()

    def _apply_wallpaper_worker(self, entry):
        try:
            proc = run(
                [
                    os.path.join(HOME, ".local/bin/wallpaper-set"),
                    entry["main"],
                    entry["side"],
                ],
                timeout=45,
            )
            error = None if proc.returncode == 0 else (proc.stderr or proc.stdout).strip()
        except Exception as exc:
            error = str(exc)
        GLib.idle_add(self._apply_wallpaper_done, entry, error)

    def _apply_wallpaper_done(self, entry, error):
        self.applying_wallpaper = False
        for button in self.wallpaper_buttons.values():
            button.set_sensitive(True)
        if error:
            self.set_wallpaper_status(f"Failed: {error[:200]}", "err")
        else:
            self.update_wallpaper_selection()
            self.load_css()
            self.set_wallpaper_status(
                f"Applied {entry['name']} — palette, lock screen and apps refreshed.", "ok"
            )
        return False

    def on_shuffle_wallpaper(self, _button):
        if self.applying_wallpaper or not self.wallpapers:
            return
        current = current_main_wallpaper()
        choices = [
            e for e in self.wallpapers if os.path.realpath(e["main"]) != current
        ] or self.wallpapers
        self.apply_wallpaper(random.choice(choices))

    # ── user page ──────────────────────────────────────────────────────────
    def build_user_page(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        outer.get_style_context().add_class("page-body")

        card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=24)
        card.get_style_context().add_class("card")

        self.user_avatar_preview = RoundedAvatar(132, 22)
        self.user_avatar_preview.set_valign(Gtk.Align.CENTER)
        card.pack_start(self.user_avatar_preview, False, False, 0)

        form = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        form.set_hexpand(True)

        form.pack_start(self.field_label("DISPLAY NAME"), False, False, 0)
        self.user_name_entry = Gtk.Entry()
        self.user_name_entry.set_placeholder_text("Your name")
        form.pack_start(self.user_name_entry, False, False, 0)

        form.pack_start(self.field_label("HANDLE"), False, False, 0)
        self.user_handle_entry = Gtk.Entry()
        self.user_handle_entry.set_placeholder_text("@user")
        form.pack_start(self.user_handle_entry, False, False, 0)

        self.user_avatar_label = Gtk.Label(label="Avatar: —")
        self.user_avatar_label.get_style_context().add_class("muted")
        self.user_avatar_label.set_halign(Gtk.Align.START)
        form.pack_start(self.user_avatar_label, False, False, 0)

        avatar_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        choose = Gtk.Button(label="Choose image…")
        choose.get_style_context().add_class("secondary-button")
        choose.set_relief(Gtk.ReliefStyle.NONE)
        choose.connect("clicked", self.on_choose_avatar)
        avatar_row.pack_start(choose, False, False, 0)
        self.user_mono_check = Gtk.CheckButton(label="Convert avatar to monochrome")
        self.user_mono_check.set_active(True)
        avatar_row.pack_start(self.user_mono_check, False, False, 0)
        form.pack_start(avatar_row, False, False, 0)

        self.user_status = Gtk.Label(label="Changes are saved for the power menu.")
        self.user_status.get_style_context().add_class("status")
        self.user_status.set_halign(Gtk.Align.START)
        form.pack_start(self.user_status, False, False, 0)

        save = Gtk.Button(label="Save profile")
        save.get_style_context().add_class("primary-button")
        save.set_relief(Gtk.ReliefStyle.NONE)
        save.set_halign(Gtk.Align.START)
        save.connect("clicked", self.on_save_user)
        form.pack_start(save, False, False, 4)

        card.pack_start(form, True, True, 0)
        outer.pack_start(card, False, False, 0)

        note = Gtk.Label(
            label="The avatar is shown above your name in the power menu (Mod+Esc). "
            "Without a custom image, Settings uses ~/.face or your Steam avatar."
        )
        note.get_style_context().add_class("muted")
        note.set_line_wrap(True)
        note.set_halign(Gtk.Align.START)
        outer.pack_start(note, False, False, 0)
        return outer


    def load_user_form(self):
        data = load_user_settings()
        self.user_name_entry.set_text(data.get("name", ""))
        self.user_handle_entry.set_text(data.get("handle", ""))
        avatar = default_avatar_path()
        self.user_avatar_selection = None
        self.user_avatar_label.set_text(f"Avatar: {avatar or 'none'}")
        self.user_avatar_preview.set_path(avatar)

    def on_choose_avatar(self, _button):
        dialog = Gtk.FileChooserDialog(
            title="Choose profile picture",
            parent=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.add_buttons(
            "Cancel", Gtk.ResponseType.CANCEL, "Open", Gtk.ResponseType.OK
        )
        image_filter = Gtk.FileFilter()
        image_filter.set_name("Images")
        for pattern in ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.bmp"):
            image_filter.add_pattern(pattern)
        dialog.add_filter(image_filter)
        response = dialog.run()
        if response == Gtk.ResponseType.OK:
            path = dialog.get_filename()
            if path:
                self.user_avatar_selection = path
                self.user_avatar_label.set_text(f"Avatar: {path}")
                self.pulse_widget(self.user_avatar_label, 0.55, 200)
                self.user_avatar_preview.set_path(path)
        dialog.destroy()

    def on_save_user(self, _button):
        name = self.user_name_entry.get_text().strip() or git_user_name()
        handle = self.user_handle_entry.get_text().strip()
        if handle and not handle.startswith("@"):
            handle = "@" + handle
        if not handle:
            handle = "@" + os.environ.get("USER", "user")

        try:
            if self.user_avatar_selection and os.path.isfile(
                self.user_avatar_selection
            ):
                ensure_dir(os.path.dirname(AVATAR_PATH))
                if shutil.which("ffmpeg"):
                    vf = "scale=512:512:force_original_aspect_ratio=increase,crop=512:512"
                    if self.user_mono_check.get_active():
                        vf = "hue=s=0," + vf
                    vf += ",format=rgb24"
                    proc = run(
                        [
                            "ffmpeg",
                            "-hide_banner",
                            "-loglevel",
                            "error",
                            "-y",
                            "-i",
                            self.user_avatar_selection,
                            "-vf",
                            vf,
                            "-frames:v",
                            "1",
                            AVATAR_PATH,
                        ],
                        timeout=30,
                    )
                    if proc.returncode != 0:
                        shutil.copy(self.user_avatar_selection, AVATAR_PATH)
                else:
                    shutil.copy(self.user_avatar_selection, AVATAR_PATH)
                self.user_avatar_selection = None
            write_json(USER_JSON, {"name": name, "handle": handle})
            self.load_user_form()
            self.pulse_status(
                self.user_status,
                "Saved — open the power menu (Mod+Esc) to see the new profile.",
                "ok",
            )
        except Exception as exc:
            self.pulse_status(self.user_status, f"Save failed: {exc}", "err")

    # ── monitors page ──────────────────────────────────────────────────────
    def build_monitors_page(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.get_style_context().add_class("page-body")

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.monitor_status = Gtk.Label(label="Detecting outputs…")
        self.monitor_status.get_style_context().add_class("status")
        self.monitor_status.set_halign(Gtk.Align.START)
        self.monitor_status.set_hexpand(True)
        top.pack_start(self.monitor_status, True, True, 0)
        refresh = Gtk.Button(label="Refresh outputs")
        refresh.get_style_context().add_class("secondary-button")
        refresh.set_relief(Gtk.ReliefStyle.NONE)
        refresh.connect("clicked", lambda _b: self.refresh_monitors())
        top.pack_end(refresh, False, False, 0)
        outer.pack_start(top, False, False, 0)

        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        content.set_vexpand(True)

        left_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        left_card.get_style_context().add_class("card")
        left_card.set_size_request(250, -1)
        title = Gtk.Label(label="OUTPUTS")
        title.get_style_context().add_class("section-title")
        title.set_halign(Gtk.Align.START)
        left_card.pack_start(title, False, False, 0)
        self.monitor_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        left_card.pack_start(self.monitor_list, False, False, 0)
        self.monitor_preview = Gtk.DrawingArea()
        self.monitor_preview.set_size_request(220, 150)
        self.monitor_preview.connect("draw", self.draw_monitor_preview)
        left_card.pack_end(self.monitor_preview, False, False, 0)
        content.pack_start(left_card, False, False, 0)

        right_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        right_card.get_style_context().add_class("card")
        right_card.set_hexpand(True)
        self.monitor_right_card = right_card

        self.monitor_heading = Gtk.Label(label="Select an output")
        self.monitor_heading.get_style_context().add_class("section-title")
        self.monitor_heading.set_halign(Gtk.Align.START)
        right_card.pack_start(self.monitor_heading, False, False, 0)

        grid = Gtk.Grid()
        grid.set_column_spacing(12)
        grid.set_row_spacing(10)
        grid.set_halign(Gtk.Align.FILL)
        self.monitor_widgets = {}
        rows = [
            ("enabled", "Enabled", "switch"),
            ("mode", "Mode", "mode"),
            ("scale", "Scale", "scale"),
            ("transform", "Rotation", "transform"),
            ("x", "Position X", "x"),
            ("y", "Position Y", "y"),
            ("vrr", "Variable refresh", "vrr"),
        ]
        for row_index, (key, label, kind) in enumerate(rows):
            label_widget = Gtk.Label(label=label)
            label_widget.set_halign(Gtk.Align.START)
            label_widget.set_hexpand(False)
            label_widget.get_style_context().add_class("muted")
            grid.attach(label_widget, 0, row_index, 1, 1)

            if kind == "switch":
                widget = Gtk.Switch()
                widget.set_halign(Gtk.Align.START)
                widget.set_active(True)
                widget.connect("state-set", lambda *_: self._queue_preview())
            elif kind == "mode":
                store = Gtk.ListStore(str)
                widget = Gtk.ComboBox.new_with_model(store)
                renderer = Gtk.CellRendererText()
                widget.pack_start(renderer, True)
                widget.add_attribute(renderer, "text", 0)
                widget.connect("changed", lambda *_: self._queue_preview())
                self.mode_store = store
            elif kind in ("x", "y"):
                widget = Gtk.SpinButton.new_with_range(-10000, 10000, 1)
                widget.set_digits(0)
                widget.connect("value-changed", lambda *_: self._queue_preview())
            elif kind == "scale":
                widget = Gtk.SpinButton.new_with_range(0.5, 4.0, 0.25)
                widget.set_digits(2)
                widget.connect("value-changed", lambda *_: self._queue_preview())
            elif kind == "transform":
                widget = Gtk.ComboBoxText()
                for ident in (
                    "normal",
                    "90",
                    "180",
                    "270",
                    "flipped",
                    "flipped-90",
                    "flipped-180",
                    "flipped-270",
                ):
                    widget.append(ident, ident)
                widget.connect("changed", lambda *_: self._queue_preview())
            else:  # vrr
                widget = Gtk.ComboBoxText()
                for ident in ("off", "on", "on-demand"):
                    widget.append(ident, ident)
                widget.set_active_id("off")
            widget.set_hexpand(True)
            grid.attach(widget, 1, row_index, 1, 1)
            self.monitor_widgets[key] = widget

        right_card.pack_start(grid, False, False, 0)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.monitor_apply = Gtk.Button(label="Apply to monitor")
        self.monitor_apply.get_style_context().add_class("primary-button")
        self.monitor_apply.set_relief(Gtk.ReliefStyle.NONE)
        self.monitor_apply.connect("clicked", self.on_apply_monitor)
        actions.pack_start(self.monitor_apply, False, False, 0)
        auto = Gtk.Button(label="Auto position")
        auto.get_style_context().add_class("secondary-button")
        auto.set_relief(Gtk.ReliefStyle.NONE)
        auto.connect("clicked", self.on_auto_position)
        actions.pack_start(auto, False, False, 0)
        saved_note = Gtk.Label(label="Saved to monitors.json · re-applied on login")
        saved_note.get_style_context().add_class("muted")
        actions.pack_end(saved_note, False, False, 0)
        right_card.pack_start(actions, False, False, 0)

        content.pack_start(right_card, True, True, 0)
        outer.pack_start(content, True, True, 0)
        return outer

    def _queue_preview(self):
        if hasattr(self, "monitor_preview"):
            self.monitor_preview.queue_draw()
            self.monitor_preview.set_opacity(0.6)
            fade_in(self.monitor_preview, duration=180, from_opacity=0.6, easing=ease_out_quint)
        return False

    def fetch_outputs(self):
        proc = run(["niri", "msg", "-j", "outputs"], timeout=8)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or "niri msg outputs failed")
        return json.loads(proc.stdout)

    def refresh_monitors(self):
        try:
            self.outputs = self.fetch_outputs()
        except Exception as exc:
            self.monitor_status.set_text(f"Could not read outputs: {exc}")
            return
        for child in self.monitor_list.get_children():
            self.monitor_list.remove(child)
        names = sorted(self.outputs)
        for name in names:
            out = self.outputs[name]
            button = Gtk.Button()
            button.get_style_context().add_class("nav-button")
            button.set_relief(Gtk.ReliefStyle.NONE)
            label = Gtk.Label()
            label.set_markup(
                f"<b>{name}</b>\n<span size='small'>{out.get('make','')} {out.get('model','')}</span>"
            )
            label.set_halign(Gtk.Align.START)
            button.add(label)
            button.connect("clicked", lambda _b, n=name: self.select_monitor(n))
            self.wire_widget_feedback(button)
            self.monitor_list.pack_start(button, False, False, 0)
            button.show_all()
        self.monitor_buttons = {
            name: self.monitor_list.get_children()[i]
            for i, name in enumerate(names)
        }
        for index, name in enumerate(names):
            button = self.monitor_buttons[name]
            button.set_opacity(0.0)
            fade_in(button, duration=300, delay=index * 50, easing=ease_out_quint)
        self.monitor_status.set_text(
            f"{len(names)} output(s) detected · {', '.join(names)}"
        )
        self.monitor_status.set_opacity(0.4)
        fade_in(self.monitor_status, duration=240, from_opacity=0.4, easing=ease_out_quint)
        if names:
            self.select_monitor(self.selected_monitor if self.selected_monitor in names else names[0])
        self.monitor_preview.queue_draw()

    def select_monitor(self, name):
        if name not in self.outputs:
            return
        previous = self.selected_monitor
        self.selected_monitor = name
        out = self.outputs[name]
        saved = self.saved_monitors.get(name, {})
        for key, button in getattr(self, "monitor_buttons", {}).items():
            ctx = button.get_style_context()
            if key == name:
                ctx.add_class("active")
            else:
                ctx.remove_class("active")
        self.monitor_heading.set_text(
            f"{name}  ·  {out.get('make','')} {out.get('model','')}"
        )

        modes = out.get("modes", [])
        self.mode_store.clear()
        mode_index = out.get("current_mode") or 0
        saved_mode = saved.get("mode")
        for index, mode in enumerate(modes):
            text = f"{mode['width']}×{mode['height']} @ {mode['refresh_rate'] / 1000:.3f} Hz"
            self.mode_store.append([text])
            if saved_mode and saved_mode == self.mode_to_string(mode):
                mode_index = index
        if modes:
            self.monitor_widgets["mode"].set_active(min(mode_index, len(modes) - 1))

        logical = out.get("logical", {})
        self.monitor_widgets["enabled"].set_active(bool(saved.get("enabled", True)))
        scale = float(saved.get("scale", logical.get("scale", 1.0)))
        self.monitor_widgets["scale"].set_value(scale)
        transform = str(saved.get("transform", logical.get("transform", "normal"))).lower()
        if transform not in ("normal", "90", "180", "270", "flipped", "flipped-90", "flipped-180", "flipped-270"):
            transform = "normal"
        self.monitor_widgets["transform"].set_active_id(transform)
        pos = saved.get("position", [logical.get("x", 0), logical.get("y", 0)])
        self.monitor_widgets["x"].set_value(pos[0])
        self.monitor_widgets["y"].set_value(pos[1])

        vrr = self.monitor_widgets["vrr"]
        vrr.set_sensitive(bool(out.get("vrr_supported", False)))
        if saved.get("vrr"):
            vrr.set_active_id(saved["vrr"])
        elif out.get("vrr_enabled"):
            vrr.set_active_id("on")
        else:
            vrr.set_active_id("off")
        if previous != name and getattr(self, "monitor_right_card", None) is not None:
            self.monitor_right_card.set_opacity(0.35)
            fade_in(self.monitor_right_card, duration=240, from_opacity=0.35, easing=ease_out_quint)
        self.monitor_preview.queue_draw()

    @staticmethod
    def mode_to_string(mode):
        return f"{mode['width']}x{mode['height']}@{mode['refresh_rate'] / 1000:.3f}"

    def pending_monitor(self):
        name = self.selected_monitor
        if not name or name not in self.outputs:
            return None
        out = self.outputs[name]
        modes = out.get("modes", [])
        mode_index = self.monitor_widgets["mode"].get_active()
        if mode_index < 0 or mode_index >= len(modes):
            mode_index = out.get("current_mode") or 0
        mode = modes[mode_index] if modes else None
        return {
            "enabled": bool(self.monitor_widgets["enabled"].get_active()),
            "mode": self.mode_to_string(mode) if mode else None,
            "scale": round(float(self.monitor_widgets["scale"].get_value()), 2),
            "transform": self.monitor_widgets["transform"].get_active_id() or "normal",
            "position": [
                int(self.monitor_widgets["x"].get_value()),
                int(self.monitor_widgets["y"].get_value()),
            ],
            "vrr": self.monitor_widgets["vrr"].get_active_id() or "off",
        }

    def draw_monitor_preview(self, _widget, cr):
        width = self.monitor_preview.get_allocated_width()
        height = self.monitor_preview.get_allocated_height()
        cr.set_source_rgba(0.04, 0.04, 0.05, 1.0)
        cr.rectangle(0, 0, width, height)
        cr.fill()
        if not self.outputs:
            return False
        rects = []
        for name, out in self.outputs.items():
            logical = out.get("logical", {})
            x, y = logical.get("x", 0), logical.get("y", 0)
            w, h = logical.get("width", 1920), logical.get("height", 1080)
            if name == self.selected_monitor:
                pending = self.pending_monitor()
                if pending and pending.get("mode"):
                    try:
                        mw, mh, _ = pending["mode"].replace("@", "x").split("x")
                        w = float(mw) / pending["scale"]
                        h = float(mh) / pending["scale"]
                        if pending["transform"] in ("90", "270", "flipped-90", "flipped-270"):
                            w, h = h, w
                        x, y = pending["position"]
                    except Exception:
                        pass
            rects.append((name, x, y, w, h))
        min_x = min(r[1] for r in rects)
        min_y = min(r[2] for r in rects)
        max_x = max(r[1] + r[3] for r in rects)
        max_y = max(r[2] + r[4] for r in rects)
        pad = 12
        scale = min(
            (width - pad * 2) / max(max_x - min_x, 1),
            (height - pad * 2) / max(max_y - min_y, 1),
        )
        offset_x = (width - (max_x - min_x) * scale) / 2 - min_x * scale
        offset_y = (height - (max_y - min_y) * scale) / 2 - min_y * scale
        for name, x, y, w, h in rects:
            rx = offset_x + x * scale
            ry = offset_y + y * scale
            rw = w * scale
            rh = h * scale
            cr.save()
            cr.set_source_rgba(0.14, 0.14, 0.16, 0.95)
            cr.rectangle(rx, ry, rw, rh)
            cr.fill_preserve()
            if name == self.selected_monitor:
                cr.set_source_rgba(1, 1, 1, 0.95)
                cr.set_line_width(2)
            else:
                cr.set_source_rgba(1, 1, 1, 0.28)
                cr.set_line_width(1)
            cr.stroke()
            cr.set_source_rgba(0.89, 0.89, 0.89, 0.95)
            cr.select_font_face("Iosevka Nerd Font")
            cr.set_font_size(11)
            cr.move_to(rx + 6, ry + 16)
            cr.show_text(name)
            cr.restore()
        return False

    def on_auto_position(self, _button):
        if not self.selected_monitor:
            return
        proc = run(
            ["niri", "msg", "output", self.selected_monitor, "position", "auto"],
            timeout=8,
        )
        if proc.returncode == 0:
            self.pulse_status(self.monitor_status, "Position set to auto.", "ok")
            self.monitor_preview.set_opacity(0.5)
            fade_in(self.monitor_preview, duration=260, from_opacity=0.5, easing=ease_out_quint)
            self.refresh_monitors()
        else:
            self.pulse_status(self.monitor_status, proc.stderr.strip()[:200], "err")

    def on_apply_monitor(self, _button):
        pending = self.pending_monitor()
        if not pending or not self.selected_monitor:
            return
        name = self.selected_monitor
        out = self.outputs.get(name, {})
        commands = []
        if not pending["enabled"]:
            commands.append(["niri", "msg", "output", name, "off"])
        else:
            commands.append(["niri", "msg", "output", name, "on"])
            if pending["mode"]:
                commands.append(["niri", "msg", "output", name, "mode", pending["mode"]])
            commands.append(["niri", "msg", "output", name, "scale", f"{pending['scale']:.2f}"])
            commands.append(["niri", "msg", "output", name, "transform", pending["transform"]])
            commands.append(
                ["niri", "msg", "output", name, "position", "set", str(pending["position"][0]), str(pending["position"][1])]
            )
            if out.get("vrr_supported"):
                if pending["vrr"] == "on-demand":
                    commands.append(["niri", "msg", "output", name, "vrr", "--on-demand", "on"])
                elif pending["vrr"] == "on":
                    commands.append(["niri", "msg", "output", name, "vrr", "on"])
                else:
                    commands.append(["niri", "msg", "output", name, "vrr", "off"])
        errors = []
        for cmd in commands:
            proc = run(cmd, timeout=8)
            if proc.returncode != 0:
                errors.append((proc.stderr or proc.stdout).strip())
        self.saved_monitors[name] = pending
        write_json(MONITORS_JSON, self.saved_monitors)
        if errors:
            self.pulse_status(
                self.monitor_status,
                f"Applied with warnings: {errors[0][:160]}",
                "err",
            )
        else:
            self.pulse_status(
                self.monitor_status,
                f"Applied {name}: {pending['mode']} · scale {pending['scale']} · {pending['transform']} · saved.",
                "ok",
            )
        self.monitor_preview.set_opacity(0.5)
        fade_in(self.monitor_preview, duration=300, from_opacity=0.5, easing=ease_out_quint)
        GLib.timeout_add(700, self._monitor_refresh_idle)

    def _monitor_refresh_idle(self):
        self.refresh_monitors()
        return False

    # ── AI page ────────────────────────────────────────────────────────────
    def build_ai_page(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        outer.get_style_context().add_class("page-body")

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.get_style_context().add_class("card")

        self.ai_connection_label = Gtk.Label(label="Checking Ollama…")
        self.ai_connection_label.get_style_context().add_class("status")
        self.ai_connection_label.set_halign(Gtk.Align.START)
        card.pack_start(self.ai_connection_label, False, False, 0)

        grid = Gtk.Grid()
        grid.set_column_spacing(12)
        grid.set_row_spacing(10)
        row = 0
        grid.attach(self.field_label("OLLAMA ENDPOINT"), 0, row, 1, 1)
        self.ai_endpoint_entry = Gtk.Entry()
        self.ai_endpoint_entry.set_hexpand(True)
        grid.attach(self.ai_endpoint_entry, 1, row, 1, 1)
        row += 1
        grid.attach(self.field_label("MODEL"), 0, row, 1, 1)
        self.ai_model_combo = Gtk.ComboBoxText.new_with_entry()
        self.ai_model_combo.set_hexpand(True)
        grid.attach(self.ai_model_combo, 1, row, 1, 1)
        row += 1
        grid.attach(self.field_label("WHISPER MODEL"), 0, row, 1, 1)
        whisper_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.ai_whisper_entry = Gtk.Entry()
        self.ai_whisper_entry.set_hexpand(True)
        whisper_row.pack_start(self.ai_whisper_entry, True, True, 0)
        whisper_choose = Gtk.Button(label="Choose…")
        whisper_choose.get_style_context().add_class("secondary-button")
        whisper_choose.set_relief(Gtk.ReliefStyle.NONE)
        whisper_choose.connect("clicked", self.on_choose_whisper)
        whisper_row.pack_end(whisper_choose, False, False, 0)
        grid.attach(whisper_row, 1, row, 1, 1)
        row += 1
        grid.attach(self.field_label("TEMPERATURE"), 0, row, 1, 1)
        temp_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.ai_temp_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 1.0, 0.05)
        self.ai_temp_scale.set_hexpand(True)
        self.ai_temp_value = Gtk.Label(label="0.20")
        self.ai_temp_scale.connect(
            "value-changed",
            lambda s: self.ai_temp_value.set_text(f"{s.get_value():.2f}"),
        )
        temp_row.pack_start(self.ai_temp_scale, True, True, 0)
        temp_row.pack_end(self.ai_temp_value, False, False, 0)
        grid.attach(temp_row, 1, row, 1, 1)
        row += 1
        grid.attach(self.field_label("TOOL ROUNDS"), 0, row, 1, 1)
        self.ai_rounds_spin = Gtk.SpinButton.new_with_range(1, 12, 1)
        self.ai_rounds_spin.set_digits(0)
        self.ai_rounds_spin.set_halign(Gtk.Align.START)
        grid.attach(self.ai_rounds_spin, 1, row, 1, 1)
        row += 1

        self.ai_voice_check = Gtk.CheckButton(label="Auto-send transcribed voice")
        self.ai_voice_check.set_active(True)
        card.pack_start(grid, False, False, 0)
        card.pack_start(self.ai_voice_check, False, False, 4)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        save = Gtk.Button(label="Save AI settings")
        save.get_style_context().add_class("primary-button")
        save.set_relief(Gtk.ReliefStyle.NONE)
        save.connect("clicked", self.on_save_ai)
        buttons.pack_start(save, False, False, 0)

        test = Gtk.Button(label="Test connection")
        test.get_style_context().add_class("secondary-button")
        test.set_relief(Gtk.ReliefStyle.NONE)
        test.connect("clicked", lambda _b: self.check_ollama())
        buttons.pack_start(test, False, False, 0)

        pull = Gtk.Button(label="Pull model")
        pull.get_style_context().add_class("secondary-button")
        pull.set_relief(Gtk.ReliefStyle.NONE)
        pull.connect("clicked", self.on_pull_model)
        buttons.pack_start(pull, False, False, 0)

        launch = Gtk.Button(label="Open assistant (Mod+Shift+X)")
        launch.get_style_context().add_class("secondary-button")
        launch.set_relief(Gtk.ReliefStyle.NONE)
        launch.connect("clicked", self.on_open_assistant)
        buttons.pack_end(launch, False, False, 0)
        card.pack_start(buttons, False, False, 2)

        self.ai_status = Gtk.Label(label="")
        self.ai_status.get_style_context().add_class("status")
        self.ai_status.set_halign(Gtk.Align.START)
        self.ai_status.set_line_wrap(True)
        card.pack_start(self.ai_status, False, False, 0)

        outer.pack_start(card, False, False, 0)

        info = Gtk.Label(
            label="The assistant runs fully locally through Ollama. It can execute shell "
            "commands as your user (full system access) via a tool loop. Whisper records "
            "from the default PipeWire microphone and transcribes entirely offline. "
            "First request with Bonsai 2 27B may take a moment while the model loads into RAM."
        )
        info.get_style_context().add_class("muted")
        info.set_line_wrap(True)
        info.set_halign(Gtk.Align.START)
        outer.pack_start(info, False, False, 0)
        return outer

    def load_ai_form(self):
        config = load_json(AI_CONFIG, AI_DEFAULTS)
        for key, value in AI_DEFAULTS.items():
            config.setdefault(key, value)
        self.ai_endpoint_entry.set_text(config["endpoint"])
        self.ai_model_combo.append_text(config["model"])
        self.ai_model_combo.set_active(0)
        self.ai_model_combo.get_child().set_text(config["model"])
        self.ai_whisper_entry.set_text(config["whisper_model"])
        self.ai_temp_scale.set_value(float(config.get("temperature", 0.2)))
        self.ai_temp_value.set_text(f"{config.get('temperature', 0.2):.2f}")
        self.ai_rounds_spin.set_value(int(config.get("max_tool_rounds", 6)))
        self.ai_voice_check.set_active(bool(config.get("voice_auto_send", True)))
        self.check_ollama()

    def ai_config_values(self):
        endpoint = self.ai_endpoint_entry.get_text().strip().rstrip("/")
        model = (self.ai_model_combo.get_active_text() or "").strip()
        return {
            "endpoint": endpoint or AI_DEFAULTS["endpoint"],
            "model": model or AI_DEFAULTS["model"],
            "whisper_model": self.ai_whisper_entry.get_text().strip()
            or AI_DEFAULTS["whisper_model"],
            "temperature": round(float(self.ai_temp_scale.get_value()), 2),
            "max_tool_rounds": int(self.ai_rounds_spin.get_value()),
            "voice_auto_send": bool(self.ai_voice_check.get_active()),
        }

    def on_save_ai(self, _button):
        config = self.ai_config_values()
        write_json(AI_CONFIG, config)
        self.ai_status.set_text(
            f"Saved — assistant will use {config['model']} at {config['endpoint']}."
        )

    def on_choose_whisper(self, _button):
        dialog = Gtk.FileChooserDialog(
            title="Choose Whisper model",
            parent=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Open", Gtk.ResponseType.OK)
        response = dialog.run()
        if response == Gtk.ResponseType.OK:
            filename = dialog.get_filename()
            if filename:
                self.ai_whisper_entry.set_text(filename)
        dialog.destroy()

    def check_ollama(self):
        config = self.ai_config_values()
        self.ai_connection_label.set_text(f"Checking {config['endpoint']}…")
        threading.Thread(target=self._check_ollama_worker, args=(config,), daemon=True).start()

    def _check_ollama_worker(self, config):
        models = []
        error = None
        version = ""
        try:
            with urllib.request.urlopen(config["endpoint"] + "/api/version", timeout=3) as resp:
                version = json.loads(resp.read().decode()).get("version", "")
            with urllib.request.urlopen(config["endpoint"] + "/api/tags", timeout=3) as resp:
                data = json.loads(resp.read().decode())
                models = [m.get("name") for m in data.get("models", []) if m.get("name")]
        except Exception as exc:
            error = str(exc)
        GLib.idle_add(self._check_ollama_done, config, version, models, error)

    def _check_ollama_done(self, config, version, models, error):
        if error:
            self.pulse_status(self.ai_connection_label, f"Ollama offline · {error[:120]}", "err")
            self.pulse_status(self.ai_status, "Start it with: sudo systemctl start ollama")
            return False
        self.pulse_status(
            self.ai_connection_label,
            f"Ollama online · v{version} · {len(models)} model(s) installed",
            "ok",
        )
        current = (self.ai_model_combo.get_active_text() or "").strip()
        self.ai_model_combo.remove_all()
        for model in models:
            self.ai_model_combo.append_text(model)
        if current and current not in models:
            self.ai_model_combo.append_text(current)
        # select saved/current model if available
        target = current or config["model"]
        for index, model in enumerate(models + ([current] if current and current not in models else [])):
            if model == target:
                self.ai_model_combo.set_active(index)
                self.ai_model_combo.get_child().set_text(target)
                break
        if models:
            self.pulse_status(self.ai_status, "Installed: " + ", ".join(models))
        return False

    def on_pull_model(self, _button):
        config = self.ai_config_values()
        model = config["model"]
        self.pulse_status(self.ai_status, f"Pulling {model}… this can take a while.")
        threading.Thread(target=self._pull_model_worker, args=(model,), daemon=True).start()

    def _pull_model_worker(self, model):
        try:
            proc = run(["ollama", "pull", model], timeout=1800)
            message = "Pull complete." if proc.returncode == 0 else (proc.stderr or proc.stdout)[-300:]
        except Exception as exc:
            message = str(exc)
        GLib.idle_add(self._pull_model_done, message)

    def _pull_model_done(self, message):
        self.pulse_status(self.ai_status, message, "ok" if "complete" in message.lower() else "err")
        self.check_ollama()
        return False

    def on_open_assistant(self, _button):
        subprocess.Popen(
            [os.path.join(HOME, ".local/bin/niri-ai")],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )


    # ── desktop page ───────────────────────────────────────────────────────
    def build_desktop_page(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.get_style_context().add_class("page-body")

        cols = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        cols.set_vexpand(True)

        left = self.make_card("LAYOUT & EFFECTS")
        grid_l = Gtk.Grid()
        grid_l.set_column_spacing(12)
        grid_l.set_row_spacing(8)
        grid_l.set_hexpand(True)
        self.d_gaps = self.make_spin(0, 64, 1, 0, 10)
        self.d_border_width = self.make_spin(0, 16, 1, 0, 2)
        self.d_corner_radius = self.make_spin(0, 32, 1, 0, 16)
        self.d_window_opacity = self.make_spin(0.55, 1.0, 0.01, 2, 0.94)
        self.d_active_opacity = self.make_spin(0.55, 1.0, 0.01, 2, 0.98)
        self.d_inactive_opacity = self.make_spin(0.35, 1.0, 0.01, 2, 0.90)
        self.d_shadow_softness = self.make_spin(0, 80, 1, 0, 38)
        self.d_shadow_on = self.make_switch(True)
        self.d_blur_passes = self.make_spin(0, 8, 1, 0, 4)
        self.d_blur_noise = self.make_spin(0.0, 0.1, 0.005, 3, 0.02)
        self.d_overview_zoom = self.make_spin(0.2, 0.8, 0.05, 2, 0.35)
        for row, (label, widget) in enumerate((
            ("Gaps", self.d_gaps),
            ("Border width", self.d_border_width),
            ("Window corner radius", self.d_corner_radius),
            ("Window opacity", self.d_window_opacity),
            ("Active window opacity", self.d_active_opacity),
            ("Inactive window opacity", self.d_inactive_opacity),
            ("Shadow softness", self.d_shadow_softness),
            ("Drop shadows", self.d_shadow_on),
            ("Blur passes", self.d_blur_passes),
            ("Blur noise", self.d_blur_noise),
            ("Overview zoom", self.d_overview_zoom),
        )):
            self.grid_row(grid_l, row, label, widget)
        left.pack_start(grid_l, False, False, 0)

        right = self.make_card("INPUT & MOTION")
        grid_r = Gtk.Grid()
        grid_r.set_column_spacing(12)
        grid_r.set_row_spacing(8)
        grid_r.set_hexpand(True)
        self.d_anim_profile = Gtk.ComboBoxText()
        for ident, label in (("smooth", "Smooth"), ("balanced", "Balanced"), ("snappy", "Snappy")):
            self.d_anim_profile.append(ident, label)
        self.d_anim_profile.set_active_id("balanced")
        self.d_anim_profile.set_hexpand(True)
        self.d_layout = Gtk.Entry()
        self.d_layout.set_placeholder_text("us")
        self.d_repeat_delay = self.make_spin(100, 1000, 10, 0, 250)
        self.d_repeat_rate = self.make_spin(10, 100, 1, 0, 35)
        self.d_tap = self.make_switch(True)
        self.d_natural_scroll = self.make_switch(True)
        self.d_dwt = self.make_switch(True)
        self.d_left_handed = self.make_switch(False)
        self.d_accel_speed = self.make_spin(-1.0, 1.0, 0.05, 2, 0.0)
        self.d_focus_follows_mouse = self.make_switch(True)
        self.d_cursor_size = self.make_spin(16, 64, 1, 0, 24)
        self.d_cursor_autohide = self.make_switch(True)
        self.d_cursor_hide_ms = self.make_spin(1000, 60000, 500, 0, 8000)
        for row, (label, widget) in enumerate((
            ("Animation profile", self.d_anim_profile),
            ("Keyboard layout", self.d_layout),
            ("Key repeat delay (ms)", self.d_repeat_delay),
            ("Key repeat rate (keys/s)", self.d_repeat_rate),
            ("Touchpad tap to click", self.d_tap),
            ("Touchpad natural scroll", self.d_natural_scroll),
            ("Touchpad disable while typing", self.d_dwt),
            ("Touchpad left-handed", self.d_left_handed),
            ("Touchpad accel speed", self.d_accel_speed),
            ("Focus follows mouse", self.d_focus_follows_mouse),
            ("Cursor size", self.d_cursor_size),
            ("Auto-hide cursor", self.d_cursor_autohide),
            ("Cursor hide delay (ms)", self.d_cursor_hide_ms),
        )):
            self.grid_row(grid_r, row, label, widget)
        right.pack_start(grid_r, False, False, 0)

        cols.pack_start(left, True, True, 0)
        cols.pack_start(right, True, True, 0)
        outer.pack_start(self.wrap_scroll(cols), True, True, 0)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        apply = Gtk.Button(label="Apply desktop settings")
        apply.get_style_context().add_class("primary-button")
        apply.set_relief(Gtk.ReliefStyle.NONE)
        apply.connect("clicked", self.on_apply_desktop)
        foot.pack_start(apply, False, False, 0)
        self.desktop_status = Gtk.Label(
            label="Edits ~/.config/niri/config.kdl — validated before writing."
        )
        self.desktop_status.get_style_context().add_class("status")
        self.desktop_status.set_hexpand(True)
        self.desktop_status.set_halign(Gtk.Align.START)
        foot.pack_start(self.desktop_status, True, True, 0)
        outer.pack_start(foot, False, False, 0)
        return outer

    def load_desktop_form(self):
        try:
            text = open(NIRI_CONFIG).read()
        except OSError:
            text = ""
        v = load_niri_values(text)
        self.d_gaps.set_value(v["gaps"])
        self.d_border_width.set_value(v["border_width"])
        self.d_corner_radius.set_value(v["corner_radius"])
        self.d_window_opacity.set_value(v["window_opacity"])
        self.d_active_opacity.set_value(v["active_opacity"])
        self.d_inactive_opacity.set_value(v["inactive_opacity"])
        self.d_shadow_softness.set_value(v["shadow_softness"])
        self.d_shadow_on.set_active(bool(v["shadow_on"]))
        self.d_blur_passes.set_value(v["blur_passes"])
        self.d_blur_noise.set_value(v["blur_noise"])
        self.d_overview_zoom.set_value(v["overview_zoom"])
        self.d_anim_profile.set_active_id(v["anim_profile"])
        self.d_layout.set_text(v["layout"])
        self.d_repeat_delay.set_value(v["repeat_delay"])
        self.d_repeat_rate.set_value(v["repeat_rate"])
        self.d_tap.set_active(bool(v["tap"]))
        self.d_natural_scroll.set_active(bool(v["natural_scroll"]))
        self.d_dwt.set_active(bool(v["dwt"]))
        self.d_left_handed.set_active(bool(v["left_handed"]))
        self.d_accel_speed.set_value(v["accel_speed"])
        self.d_focus_follows_mouse.set_active(bool(v["focus_follows_mouse"]))
        self.d_cursor_size.set_value(v["cursor_size"])
        self.d_cursor_autohide.set_active(bool(v["cursor_autohide"]))
        self.d_cursor_hide_ms.set_value(v["cursor_hide_ms"])

    def desktop_values(self):
        return {
            "gaps": int(self.d_gaps.get_value()),
            "border_width": int(self.d_border_width.get_value()),
            "corner_radius": int(self.d_corner_radius.get_value()),
            "window_opacity": round(self.d_window_opacity.get_value(), 2),
            "active_opacity": round(self.d_active_opacity.get_value(), 2),
            "inactive_opacity": round(self.d_inactive_opacity.get_value(), 2),
            "shadow_on": bool(self.d_shadow_on.get_active()),
            "shadow_softness": int(self.d_shadow_softness.get_value()),
            "blur_passes": int(self.d_blur_passes.get_value()),
            "blur_noise": round(self.d_blur_noise.get_value(), 3),
            "overview_zoom": round(self.d_overview_zoom.get_value(), 2),
            "cursor_size": int(self.d_cursor_size.get_value()),
            "cursor_autohide": bool(self.d_cursor_autohide.get_active()),
            "cursor_hide_ms": int(self.d_cursor_hide_ms.get_value()),
            "layout": (self.d_layout.get_text() or "us").strip(),
            "repeat_delay": int(self.d_repeat_delay.get_value()),
            "repeat_rate": int(self.d_repeat_rate.get_value()),
            "tap": bool(self.d_tap.get_active()),
            "natural_scroll": bool(self.d_natural_scroll.get_active()),
            "dwt": bool(self.d_dwt.get_active()),
            "left_handed": bool(self.d_left_handed.get_active()),
            "accel_speed": round(self.d_accel_speed.get_value(), 2),
            "focus_follows_mouse": bool(self.d_focus_follows_mouse.get_active()),
            "anim_profile": self.d_anim_profile.get_active_id() or "balanced",
        }

    def on_apply_desktop(self, _button):
        try:
            old_text = open(NIRI_CONFIG).read()
        except OSError as exc:
            self.pulse_status(self.desktop_status, f"Could not read config: {exc}", "err")
            return
        new_text = apply_niri_values(old_text, self.desktop_values())
        tmp_path = os.path.join("/tmp", f"niri-settings-validate-{os.getpid()}.kdl")
        try:
            with open(tmp_path, "w") as handle:
                handle.write(new_text)
            proc = run(["niri", "validate", "-c", tmp_path], timeout=10)
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip().splitlines()
            message = detail[-1] if detail else "invalid config"
            self.pulse_status(self.desktop_status, f"Not applied: {message[:180]}", "err")
            return
        try:
            with open(NIRI_CONFIG, "w") as handle:
                handle.write(new_text)
        except OSError as exc:
            self.pulse_status(self.desktop_status, f"Write failed: {exc}", "err")
            return
        self.pulse_status(self.desktop_status, "Applied — Niri reloaded the configuration.", "ok")

    # ── idle & lock page ───────────────────────────────────────────────────
    def build_idle_page(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.get_style_context().add_class("page-body")
        cols = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        cols.set_vexpand(True)

        left = self.make_card("IDLE & POWER")
        gl = Gtk.Grid()
        gl.set_column_spacing(12)
        gl.set_row_spacing(8)
        gl.set_hexpand(True)
        self.i_lock_timeout = self.make_spin(0, 7200, 30, 0, 600)
        self.i_dpms_timeout = self.make_spin(0, 14400, 30, 0, 900)
        self.i_lock_before_sleep = self.make_switch(True)
        self.i_wake_monitors = self.make_switch(True)
        for row, (label, widget) in enumerate((
            ("Lock after (seconds, 0 = off)", self.i_lock_timeout),
            ("Display off after (seconds, 0 = off)", self.i_dpms_timeout),
            ("Lock before sleep", self.i_lock_before_sleep),
            ("Wake displays after resume", self.i_wake_monitors),
        )):
            self.grid_row(gl, row, label, widget)
        left.pack_start(gl, False, False, 0)
        note = Gtk.Label(
            label="Timeouts are written to ~/.config/swayidle/config and swayidle is restarted. Timeout and sleep both open the KDE-style lock screen."
        )
        note.get_style_context().add_class("muted")
        note.set_line_wrap(True)
        note.set_halign(Gtk.Align.START)
        left.pack_start(note, False, False, 0)

        right = self.make_card("LOCK SCREEN")
        gr = Gtk.Grid()
        gr.set_column_spacing(12)
        gr.set_row_spacing(8)
        gr.set_hexpand(True)
        self.l_24h = self.make_switch(True)
        self.l_seconds = self.make_switch(False)
        self.l_show_failed = self.make_switch(True)
        self.l_dim = self.make_spin(0, 65, 5, 0, 20)
        for row, (label, widget) in enumerate((
            ("24-hour clock", self.l_24h),
            ("Show seconds", self.l_seconds),
            ("Show failed attempts", self.l_show_failed),
            ("Background tint (%)", self.l_dim),
        )):
            self.grid_row(gr, row, label, widget)
        right.pack_start(gr, False, False, 0)
        note2 = Gtk.Label(
            label="Applied to ~/.config/niri-lock/config.json — takes effect on the next lock. The lock screen shows a large clock, avatar/password field and session menu."
        )
        note2.get_style_context().add_class("muted")
        note2.set_line_wrap(True)
        note2.set_halign(Gtk.Align.START)
        right.pack_start(note2, False, False, 0)

        cols.pack_start(left, True, True, 0)
        cols.pack_start(right, True, True, 0)
        outer.pack_start(self.wrap_scroll(cols), True, True, 0)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        apply = Gtk.Button(label="Apply idle & lock")
        apply.get_style_context().add_class("primary-button")
        apply.set_relief(Gtk.ReliefStyle.NONE)
        apply.connect("clicked", self.on_apply_idle)
        foot.pack_start(apply, False, False, 0)
        lock_now = Gtk.Button(label="Lock now")
        lock_now.get_style_context().add_class("secondary-button")
        lock_now.set_relief(Gtk.ReliefStyle.NONE)
        lock_now.connect("clicked", self.on_lock_now)
        foot.pack_start(lock_now, False, False, 0)
        self.idle_status = Gtk.Label(label="Timers update swayidle; lock styling updates on next lock.")
        self.idle_status.get_style_context().add_class("status")
        self.idle_status.set_hexpand(True)
        self.idle_status.set_halign(Gtk.Align.START)
        foot.pack_start(self.idle_status, True, True, 0)
        outer.pack_start(foot, False, False, 0)
        return outer

    def load_idle_form(self):
        v = read_structure_values()
        self.i_lock_timeout.set_value(v["lock_timeout"])
        self.i_dpms_timeout.set_value(v["dpms_timeout"])
        self.i_lock_before_sleep.set_active(bool(v["lock_before_sleep"]))
        self.i_wake_monitors.set_active(bool(v["wake_monitors"]))
        self.l_24h.set_active(bool(v["lock_24h"]))
        self.l_seconds.set_active(bool(v["lock_seconds"]))
        self.l_show_failed.set_active(bool(v["show_failed"]))
        self.l_dim.set_value(v["lock_dim"])

    def on_apply_idle(self, _button):
        values = {
            "lock_timeout": int(self.i_lock_timeout.get_value()),
            "dpms_timeout": int(self.i_dpms_timeout.get_value()),
            "lock_before_sleep": bool(self.i_lock_before_sleep.get_active()),
            "wake_monitors": bool(self.i_wake_monitors.get_active()),
            "lock_24h": bool(self.l_24h.get_active()),
            "lock_seconds": bool(self.l_seconds.get_active()),
            "show_failed": bool(self.l_show_failed.get_active()),
            "lock_dim": int(self.l_dim.get_value()),
        }
        try:
            apply_structure_values(values)
        except Exception as exc:
            self.pulse_status(self.idle_status, f"Write failed: {exc}", "err")
            return
        proc = run(["systemctl", "--user", "restart", "swayidle-glass.service"], timeout=8)
        if proc.returncode == 0:
            self.pulse_status(self.idle_status, "Applied — swayidle restarted and lock screen updated.", "ok")
        else:
            detail = (proc.stderr or proc.stdout).strip()[:140]
            self.pulse_status(self.idle_status, f"Saved, but swayidle restart failed: {detail}", "err")

    def on_lock_now(self, _button):
        self.close_animated()
        def _launch():
            subprocess.Popen(
                ["/home/tuff/.local/bin/niri-lock"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return False
        delayed(190, _launch)

    # ── notifications page ─────────────────────────────────────────────────
    def build_notifications_page(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.get_style_context().add_class("page-body")
        cols = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        cols.set_vexpand(True)

        left = self.make_card("POPUPS")
        gl = Gtk.Grid()
        gl.set_column_spacing(12)
        gl.set_row_spacing(8)
        gl.set_hexpand(True)
        self.n_dnd = self.make_switch(False)
        self.n_dnd.connect("state-set", self.on_dnd_state_set)
        self.n_timeout = self.make_spin(0, 120, 1, 0, 8)
        self.n_timeout_low = self.make_spin(0, 120, 1, 0, 5)
        self.n_width = self.make_spin(280, 640, 10, 0, 400)
        self.n_pos_x = self.make_combo(["right", "left"], "right")
        self.n_pos_y = self.make_combo(["top", "bottom"], "top")
        self.n_hide_on_clear = self.make_switch(False)
        self.n_hide_on_action = self.make_switch(True)
        self.n_fit = self.make_switch(False)
        self.n_grouping = self.make_switch(True)
        for row, (label, widget) in enumerate((
            ("Do Not Disturb", self.n_dnd),
            ("Timeout (seconds)", self.n_timeout),
            ("Low priority timeout (s)", self.n_timeout_low),
            ("Popup width", self.n_width),
            ("Popup position X", self.n_pos_x),
            ("Popup position Y", self.n_pos_y),
            ("Hide on clear", self.n_hide_on_clear),
            ("Hide on action", self.n_hide_on_action),
            ("Fit to screen", self.n_fit),
            ("Group notifications", self.n_grouping),
        )):
            self.grid_row(gl, row, label, widget)
        left.pack_start(gl, False, False, 0)

        right = self.make_card("TOAST APPEARANCE")
        gr = Gtk.Grid()
        gr.set_column_spacing(12)
        gr.set_row_spacing(8)
        gr.set_hexpand(True)
        self.n_img_height = self.make_spin(80, 260, 10, 0, 120)
        self.n_img_width = self.make_spin(120, 360, 10, 0, 220)
        self.n_transition = self.make_spin(0, 1000, 20, 0, 300)
        self.n_image_vis = self.make_combo(["when-available", "always", "never"], "when-available")
        self.n_relative_ts = self.make_switch(True)
        self.n_inline_replies = self.make_switch(True)
        self.n_2fa_action = self.make_switch(True)
        for row, (label, widget) in enumerate((
            ("Body image height", self.n_img_height),
            ("Body image width", self.n_img_width),
            ("Notification animation (ms)", self.n_transition),
            ("Image visibility", self.n_image_vis),
            ("Relative timestamps", self.n_relative_ts),
            ("Inline replies", self.n_inline_replies),
            ("2FA action button", self.n_2fa_action),
        )):
            self.grid_row(gr, row, label, widget)
        right.pack_start(gr, False, False, 0)
        note = Gtk.Label(
            label="DND toggles immediately and is shared with the Control Centre. Other options write ~/.config/swaync/config.json and reload SwayNC."
        )
        note.get_style_context().add_class("muted")
        note.set_line_wrap(True)
        note.set_halign(Gtk.Align.START)
        right.pack_start(note, False, False, 0)

        cols.pack_start(left, True, True, 0)
        cols.pack_start(right, True, True, 0)
        outer.pack_start(self.wrap_scroll(cols), True, True, 0)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        apply = Gtk.Button(label="Apply notification settings")
        apply.get_style_context().add_class("primary-button")
        apply.set_relief(Gtk.ReliefStyle.NONE)
        apply.connect("clicked", self.on_apply_notifications)
        foot.pack_start(apply, False, False, 0)
        self.notifications_status = Gtk.Label(label="Changes reload SwayNC without restarting it.")
        self.notifications_status.get_style_context().add_class("status")
        self.notifications_status.set_hexpand(True)
        self.notifications_status.set_halign(Gtk.Align.START)
        foot.pack_start(self.notifications_status, True, True, 0)
        outer.pack_start(foot, False, False, 0)
        return outer

    def load_notifications_form(self):
        config = load_json(SWAYNC_CONFIG, {})
        self.n_timeout.set_value(int(config.get("timeout", 8)))
        self.n_timeout_low.set_value(int(config.get("timeout-low", 5)))
        self.n_width.set_value(int(config.get("notification-window-width", 400)))
        self.n_pos_x.set_active(["right", "left"].index(config.get("positionX", "right")) if config.get("positionX", "right") in ("right", "left") else 0)
        self.n_pos_y.set_active(["top", "bottom"].index(config.get("positionY", "top")) if config.get("positionY", "top") in ("top", "bottom") else 0)
        self.n_hide_on_clear.set_active(bool(config.get("hide-on-clear", False)))
        self.n_hide_on_action.set_active(bool(config.get("hide-on-action", True)))
        self.n_fit.set_active(bool(config.get("fit-to-screen", False)))
        self.n_grouping.set_active(bool(config.get("notification-grouping", True)))
        self.n_img_height.set_value(int(config.get("notification-body-image-height", 120)))
        self.n_img_width.set_value(int(config.get("notification-body-image-width", 220)))
        self.n_transition.set_value(int(config.get("transition-time", 300)))
        vis = config.get("image-visibility", "when-available")
        self.n_image_vis.set_active(["when-available", "always", "never"].index(vis) if vis in ("when-available", "always", "never") else 0)
        self.n_relative_ts.set_active(bool(config.get("relative-timestamps", True)))
        self.n_inline_replies.set_active(bool(config.get("notification-inline-replies", True)))
        self.n_2fa_action.set_active(bool(config.get("notification-2fa-action", True)))
        proc = run(["swaync-client", "-D"], timeout=3)
        state = (proc.stdout or "").strip().lower() == "true" if proc.returncode == 0 else False
        self._dnd_guard = True
        self.n_dnd.set_active(state)
        self._dnd_guard = False

    def on_dnd_state_set(self, _switch, state):
        if self._dnd_guard:
            return False
        proc = run(["swaync-client", "-dn" if state else "-df"], timeout=4)
        if proc.returncode == 0:
            self.pulse_status(
                self.notifications_status,
                "Do Not Disturb on." if state else "Do Not Disturb off.",
                "ok",
            )
        else:
            self.pulse_status(self.notifications_status, "Could not change Do Not Disturb.", "err")
        return False

    def on_apply_notifications(self, _button):
        config = load_json(SWAYNC_CONFIG, {})
        config.update({
            "timeout": int(self.n_timeout.get_value()),
            "timeout-low": int(self.n_timeout_low.get_value()),
            "notification-window-width": int(self.n_width.get_value()),
            "positionX": self.n_pos_x.get_active_text() or "right",
            "positionY": self.n_pos_y.get_active_text() or "top",
            "hide-on-clear": bool(self.n_hide_on_clear.get_active()),
            "hide-on-action": bool(self.n_hide_on_action.get_active()),
            "fit-to-screen": bool(self.n_fit.get_active()),
            "notification-grouping": bool(self.n_grouping.get_active()),
            "notification-body-image-height": int(self.n_img_height.get_value()),
            "notification-body-image-width": int(self.n_img_width.get_value()),
            "transition-time": int(self.n_transition.get_value()),
            "image-visibility": self.n_image_vis.get_active_text() or "when-available",
            "relative-timestamps": bool(self.n_relative_ts.get_active()),
            "notification-inline-replies": bool(self.n_inline_replies.get_active()),
            "notification-2fa-action": bool(self.n_2fa_action.get_active()),
        })
        try:
            write_json(SWAYNC_CONFIG, config)
        except Exception as exc:
            self.pulse_status(self.notifications_status, f"Write failed: {exc}", "err")
            return
        proc = run(["swaync-client", "-R"], timeout=5)
        if proc.returncode == 0:
            self.pulse_status(self.notifications_status, "Applied — SwayNC reloaded the configuration.", "ok")
        else:
            self.pulse_status(self.notifications_status, "Saved, but SwayNC reload failed.", "err")

    # ── terminal & launcher page ───────────────────────────────────────────
    def build_terminal_page(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.get_style_context().add_class("page-body")
        cols = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        cols.set_vexpand(True)

        left = self.make_card("KITTY TERMINAL")
        gl = Gtk.Grid()
        gl.set_column_spacing(12)
        gl.set_row_spacing(8)
        gl.set_hexpand(True)
        self.k_font_size = self.make_spin(8, 28, 0.5, 1, 12)
        self.k_opacity = self.make_spin(0.3, 1.0, 0.05, 2, 0.80)
        self.k_padding = self.make_spin(0, 48, 1, 0, 18)
        self.k_trail = self.make_spin(0, 12, 1, 0, 6)
        self.k_cursor_shape = self.make_combo(["beam", "block", "underline"], "beam")
        self.k_blur = self.make_spin(0, 64, 1, 0, 0)
        for row, (label, widget) in enumerate((
            ("Font size", self.k_font_size),
            ("Background opacity", self.k_opacity),
            ("Window padding", self.k_padding),
            ("Cursor trail length", self.k_trail),
            ("Cursor shape", self.k_cursor_shape),
            ("Background blur (0 = off)", self.k_blur),
        )):
            self.grid_row(gl, row, label, widget)
        left.pack_start(gl, False, False, 0)
        note = Gtk.Label(
            label="Kitty reads ~/.config/kitty/kitty.conf when a new terminal opens or you reload it (Ctrl+Shift+F5)."
        )
        note.get_style_context().add_class("muted")
        note.set_line_wrap(True)
        note.set_halign(Gtk.Align.START)
        left.pack_start(note, False, False, 0)

        right = self.make_card("FUZZEL LAUNCHER")
        gr = Gtk.Grid()
        gr.set_column_spacing(12)
        gr.set_row_spacing(8)
        gr.set_hexpand(True)
        self.f_width = self.make_spin(30, 80, 1, 0, 44)
        self.f_lines = self.make_spin(4, 24, 1, 0, 10)
        self.f_font_size = self.make_spin(8, 24, 1, 0, 12)
        for row, (label, widget) in enumerate((
            ("Window width (columns)", self.f_width),
            ("Visible lines", self.f_lines),
            ("Font size", self.f_font_size),
        )):
            self.grid_row(gr, row, label, widget)
        right.pack_start(gr, False, False, 0)
        note2 = Gtk.Label(
            label="Settings apply on the next Fuzzel launch; a 70 ms filter debounce keeps typing smooth and responsive."
        )
        note2.get_style_context().add_class("muted")
        note2.set_line_wrap(True)
        note2.set_halign(Gtk.Align.START)
        right.pack_start(note2, False, False, 0)

        cols.pack_start(left, True, True, 0)
        cols.pack_start(right, True, True, 0)
        outer.pack_start(self.wrap_scroll(cols), True, True, 0)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        apply = Gtk.Button(label="Apply terminal & launcher")
        apply.get_style_context().add_class("primary-button")
        apply.set_relief(Gtk.ReliefStyle.NONE)
        apply.connect("clicked", self.on_apply_terminal)
        foot.pack_start(apply, False, False, 0)
        self.terminal_status = Gtk.Label(
            label="Writes kitty.conf and fuzzel.ini; Fuzzel config is checked before saving."
        )
        self.terminal_status.get_style_context().add_class("status")
        self.terminal_status.set_hexpand(True)
        self.terminal_status.set_halign(Gtk.Align.START)
        foot.pack_start(self.terminal_status, True, True, 0)
        outer.pack_start(foot, False, False, 0)
        return outer

    def load_terminal_form(self):
        v = read_launch_values()
        self.k_font_size.set_value(v["kitty_font_size"])
        self.k_opacity.set_value(v["kitty_opacity"])
        self.k_padding.set_value(v["kitty_padding"])
        self.k_trail.set_value(v["kitty_cursor_trail"])
        shapes = ["beam", "block", "underline"]
        self.k_cursor_shape.set_active(shapes.index(v["kitty_cursor_shape"]) if v["kitty_cursor_shape"] in shapes else 0)
        self.k_blur.set_value(v["kitty_blur"])
        self.f_width.set_value(v["fuzzel_width"])
        self.f_lines.set_value(v["fuzzel_lines"])
        self.f_font_size.set_value(v["fuzzel_font_size"])

    def on_apply_terminal(self, _button):
        values = {
            "kitty_font_size": float(self.k_font_size.get_value()),
            "kitty_opacity": float(self.k_opacity.get_value()),
            "kitty_padding": int(self.k_padding.get_value()),
            "kitty_cursor_trail": int(self.k_trail.get_value()),
            "kitty_cursor_shape": self.k_cursor_shape.get_active_text() or "beam",
            "kitty_blur": int(self.k_blur.get_value()),
            "fuzzel_width": int(self.f_width.get_value()),
            "fuzzel_lines": int(self.f_lines.get_value()),
            "fuzzel_font_size": int(self.f_font_size.get_value()),
        }
        try:
            old_fuzzel = open(FUZZEL_CONFIG).read()
        except OSError:
            old_fuzzel = ""
        try:
            apply_launch_values(values)
        except Exception as exc:
            self.pulse_status(self.terminal_status, f"Write failed: {exc}", "err")
            return
        proc = run(["fuzzel", "--check-config"], timeout=5)
        if proc.returncode != 0:
            try:
                with open(FUZZEL_CONFIG, "w") as handle:
                    handle.write(old_fuzzel)
            except OSError:
                pass
            detail = (proc.stderr or proc.stdout).strip()[:140]
            self.pulse_status(self.terminal_status, f"Not applied — invalid Fuzzel config: {detail}", "err")
            return
        self.pulse_status(
            self.terminal_status,
            "Saved — new kitty windows and Fuzzel launches use these values.",
            "ok",
        )

    # ── crosshair page ─────────────────────────────────────────────────────
    def build_crosshair_page(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.get_style_context().add_class("page-body")
        cols = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        cols.set_vexpand(True)

        left = self.make_card("OVERLAY")
        gl = Gtk.Grid()
        gl.set_column_spacing(12)
        gl.set_row_spacing(8)
        gl.set_hexpand(True)
        self.x_enabled = self.make_switch(False)
        self.x_style = self.make_combo(
            [xhair.STYLE_LABELS[style] for style in xhair.STYLES], "Cross"
        )
        self.x_size = self.make_spin(4, 64, 1, 0, 14)
        self.x_thickness = self.make_spin(1, 8, 1, 0, 2)
        self.x_gap = self.make_spin(0, 32, 1, 0, 4)
        self.x_dot_radius = self.make_spin(1, 12, 1, 0, 2)
        for row, (label, widget) in enumerate((
            ("Enable crosshair", self.x_enabled),
            ("Style", self.x_style),
            ("Arm length (px)", self.x_size),
            ("Thickness (px)", self.x_thickness),
            ("Center gap (px)", self.x_gap),
            ("Dot radius (px)", self.x_dot_radius),
        )):
            self.grid_row(gl, row, label, widget)
        left.pack_start(gl, False, False, 0)
        note = Gtk.Label(
            label="Click-through overlay centered on the focused monitor. Lives above fullscreen games; toggle any time with Mod+Alt+C."
        )
        note.get_style_context().add_class("muted")
        note.set_line_wrap(True)
        note.set_halign(Gtk.Align.START)
        left.pack_start(note, False, False, 0)

        right = self.make_card("APPEARANCE & PREVIEW")
        gr = Gtk.Grid()
        gr.set_column_spacing(12)
        gr.set_row_spacing(8)
        gr.set_hexpand(True)
        self.x_color = Gtk.ColorButton()
        self.x_color.set_title("Crosshair color")
        self.x_color.set_hexpand(False)
        rgba = Gdk.RGBA()
        rgba.red, rgba.green, rgba.blue, rgba.alpha = 1.0, 1.0, 1.0, 1.0
        self.x_color.set_rgba(rgba)
        self.x_opacity = self.make_spin(10, 100, 5, 0, 90)
        self.x_outline = self.make_switch(True)
        self.x_offset_x = self.make_spin(-64, 64, 1, 0, 0)
        self.x_offset_y = self.make_spin(-64, 64, 1, 0, 0)
        for row, (label, widget) in enumerate((
            ("Color", self.x_color),
            ("Opacity (%)", self.x_opacity),
            ("Outline", self.x_outline),
            ("Offset X (px)", self.x_offset_x),
            ("Offset Y (px)", self.x_offset_y),
        )):
            self.grid_row(gr, row, label, widget)
        right.pack_start(gr, False, False, 0)
        self.x_preview = CrosshairPreview()
        right.pack_start(self.x_preview, True, True, 6)

        cols.pack_start(left, True, True, 0)
        cols.pack_start(right, True, True, 0)
        outer.pack_start(self.wrap_scroll(cols), True, True, 0)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        apply = Gtk.Button(label="Apply crosshair")
        apply.get_style_context().add_class("primary-button")
        apply.set_relief(Gtk.ReliefStyle.NONE)
        apply.connect("clicked", self.on_apply_crosshair)
        foot.pack_start(apply, False, False, 0)
        reset = Gtk.Button(label="Reset")
        reset.get_style_context().add_class("secondary-button")
        reset.set_relief(Gtk.ReliefStyle.NONE)
        reset.connect("clicked", self.on_reset_crosshair)
        foot.pack_start(reset, False, False, 0)
        self.crosshair_status = Gtk.Label(
            label="Live preview updates as you type. Apply saves and refreshes the overlay."
        )
        self.crosshair_status.get_style_context().add_class("status")
        self.crosshair_status.set_hexpand(True)
        self.crosshair_status.set_halign(Gtk.Align.START)
        foot.pack_start(self.crosshair_status, True, True, 0)
        outer.pack_start(foot, False, False, 0)

        self.x_style.connect("changed", self.update_crosshair_preview)
        for spin in (
            self.x_size,
            self.x_thickness,
            self.x_gap,
            self.x_dot_radius,
            self.x_opacity,
            self.x_offset_x,
            self.x_offset_y,
        ):
            spin.connect("value-changed", self.update_crosshair_preview)
        self.x_enabled.connect("notify::active", self.update_crosshair_preview)
        self.x_outline.connect("notify::active", self.update_crosshair_preview)
        self.x_color.connect("color-set", self.update_crosshair_preview)
        return outer

    def load_crosshair_form(self, cfg=None):
        values = xhair.normalize_config(cfg if cfg is not None else xhair.load_config())
        self._xhair_loading = True
        try:
            self.x_enabled.set_active(bool(values["enabled"]))
            style_index = xhair.STYLES.index(values["style"]) if values["style"] in xhair.STYLES else 0
            self.x_style.set_active(style_index)
            self.x_size.set_value(int(values["size"]))
            self.x_thickness.set_value(int(values["thickness"]))
            self.x_gap.set_value(int(values["gap"]))
            self.x_dot_radius.set_value(int(values["dot_radius"]))
            self.x_opacity.set_value(int(round(float(values["opacity"]) * 100)))
            self.x_outline.set_active(bool(values["outline"]))
            self.x_offset_x.set_value(int(values["offset_x"]))
            self.x_offset_y.set_value(int(values["offset_y"]))
            r, g, b = xhair.parse_hex(values["color"])
            rgba = Gdk.RGBA()
            rgba.red, rgba.green, rgba.blue, rgba.alpha = r, g, b, 1.0
            self.x_color.set_rgba(rgba)
        finally:
            self._xhair_loading = False
        self.update_crosshair_preview()

    def crosshair_values(self):
        index = self.x_style.get_active()
        style = xhair.STYLES[index] if 0 <= index < len(xhair.STYLES) else "cross"
        rgba = self.x_color.get_rgba()
        return xhair.normalize_config(
            {
                "enabled": bool(self.x_enabled.get_active()),
                "style": style,
                "size": int(self.x_size.get_value()),
                "thickness": int(self.x_thickness.get_value()),
                "gap": int(self.x_gap.get_value()),
                "dot_radius": int(self.x_dot_radius.get_value()),
                "offset_x": int(self.x_offset_x.get_value()),
                "offset_y": int(self.x_offset_y.get_value()),
                "opacity": int(self.x_opacity.get_value()) / 100.0,
                "color": xhair.rgb_to_hex(rgba.red, rgba.green, rgba.blue),
                "outline": bool(self.x_outline.get_active()),
            }
        )

    def update_crosshair_preview(self, *_args):
        if getattr(self, "_xhair_loading", False):
            return
        if hasattr(self, "x_preview") and self.x_preview is not None:
            self.x_preview.set_config(self.crosshair_values())

    def on_apply_crosshair(self, _button=None):
        cfg = self.crosshair_values()
        try:
            xhair.save_config(cfg)
        except Exception as exc:
            self.pulse_status(self.crosshair_status, f"Write failed: {exc}", "err")
            return
        pid = None
        try:
            with open(xhair.PIDFILE) as handle:
                pid = int(handle.read().strip())
        except Exception:
            pid = None
        alive = False
        if pid:
            try:
                os.kill(pid, 0)
                alive = True
            except OSError:
                alive = False
        if alive:
            try:
                os.kill(pid, signal.SIGUSR1)
            except OSError:
                pass
        else:
            try:
                subprocess.Popen(
                    ["/home/tuff/.local/bin/niri-crosshair"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except Exception:
                pass
        message = (
            "Saved — crosshair overlay visible (Mod+Alt+C toggles)."
            if cfg["enabled"]
            else "Saved — crosshair hidden (Mod+Alt+C toggles)."
        )
        self.pulse_status(self.crosshair_status, message, "ok")
        self.x_preview.set_opacity(0.78)
        fade_in(self.x_preview, duration=260, from_opacity=0.78, easing=ease_out_quint)

    def on_reset_crosshair(self, _button=None):
        self.load_crosshair_form(xhair.DEFAULT_CONFIG)
        self.pulse_status(
            self.crosshair_status,
            "Defaults loaded — press Apply crosshair to save.",
            "normal",
        )

    # ── wallpaper transition preference ────────────────────────────────────
    def load_wallpaper_prefs(self):
        prefs = load_json(PREFS_JSON, {})
        try:
            value = float(prefs.get("wallpaper_transition", 1.35))
        except (TypeError, ValueError):
            value = 1.35
        if hasattr(self, "wallpaper_transition_spin"):
            self.wallpaper_transition_spin.set_value(max(0.3, min(3.0, value)))

    def on_save_wallpaper_transition(self, _button):
        prefs = load_json(PREFS_JSON, {})
        value = round(float(self.wallpaper_transition_spin.get_value()), 2)
        prefs["wallpaper_transition"] = value
        try:
            write_json(PREFS_JSON, prefs)
        except Exception as exc:
            self.set_wallpaper_status(f"Could not save transition: {exc}", "err")
            return
        self.set_wallpaper_status(f"Transition saved — the next wallpaper switch uses {value:.2f}s.", "ok")
        self.pulse_widget(self.wallpaper_transition_spin, 0.65, 180)



def main():
    GLib.set_prgname("niri-settings")
    GLib.set_application_name("Niri Settings")
    page = "wallpaper"
    args = sys.argv[1:]
    if "--page" in args:
        index = args.index("--page")
        if index + 1 < len(args):
            page = args[index + 1]
    app = SettingsApp(page)
    app.connect("destroy", Gtk.main_quit)
    Gtk.main()


if __name__ == "__main__":
    main()
