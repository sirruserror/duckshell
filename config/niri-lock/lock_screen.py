#!/usr/bin/env python3
"""duckshell — KDE-style lock / login screen for Niri.

Shown after idle timeout and before sleep via niri-lock.  Monochrome frosted
wallpaper, large clock/date, user avatar, password entry and a session menu
(Suspend / Restart / Shut down).  Authentication uses PAM via libpam.
"""
import ctypes
import fcntl
import json
import math
import os
import pwd
import signal
import subprocess
import sys
import threading
import time

os.environ.setdefault("GDK_BACKEND", "wayland")

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("GtkLayerShell", "0.1")

from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, GtkLayerShell

HOME = os.path.expanduser("~")
LOCK_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "niri-lock"
)
STYLE_PATH = os.path.join(LOCK_DIR, "style.css")
CONFIG_PATH = os.path.join(LOCK_DIR, "config.json")
SWAYLOCK_CONFIG = os.path.join(HOME, ".config/swaylock/config")
USER_JSON = os.path.join(HOME, ".config/power-menu/user.json")
AVATAR_PATH = os.path.join(HOME, ".config/power-menu/avatar.png")
WALLPAPER_DIR = os.path.join(HOME, ".config/niri/wallpapers")
NIRI_CONFIG = os.path.join(HOME, ".config/niri/config.kdl")
RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
PIDFILE = os.path.join(RUNTIME_DIR, "niri-lock.pid")
LOCKFILE = os.path.join(RUNTIME_DIR, "niri-lock.lock")
LOCK_BIN = os.path.join(HOME, ".local/bin/niri-lock")

sys.path.insert(0, os.path.join(HOME, ".config/niri-anim"))
from anim import (  # noqa: E402
    animate,
    delayed,
    fade_in,
    fade_out,
    ease_in_cubic,
    ease_out_cubic,
    ease_out_quint,
    slide_fade_in,
)

DEFAULT_CONFIG = {
    "clock_24h": True,
    "show_seconds": False,
    "show_failed": True,
    "dim": 0.20,
}


# ── config / user / wallpaper helpers ─────────────────────────────────────────
def load_lock_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH) as handle:
            data = json.load(handle)
        if isinstance(data, dict):
            for key in cfg:
                if key in data:
                    cfg[key] = data[key]
    except Exception:
        pass
    try:
        cfg["dim"] = max(0.0, min(0.8, float(cfg["dim"])))
    except Exception:
        cfg["dim"] = DEFAULT_CONFIG["dim"]
    return cfg


def load_user():
    name = os.environ.get("USER", "user")
    handle = "@" + name
    try:
        with open(USER_JSON) as f:
            data = json.load(f)
        if isinstance(data, dict):
            name = data.get("name") or name
            handle = data.get("handle") or handle
    except Exception:
        pass
    return name, handle


def load_avatar_pixbuf(size):
    if not os.path.isfile(AVATAR_PATH):
        return None
    try:
        pb = GdkPixbuf.Pixbuf.new_from_file(AVATAR_PATH)
        w, h = pb.get_width(), pb.get_height()
        if w <= 0 or h <= 0:
            return None
        scale = max(size / w, size / h)
        nw, nh = max(size, int(math.ceil(w * scale))), max(size, int(math.ceil(h * scale)))
        if (nw, nh) != (w, h):
            pb = pb.scale_simple(nw, nh, GdkPixbuf.InterpType.BILINEAR)
        x, y = (nw - size) // 2, (nh - size) // 2
        return pb.new_subpixbuf(x, y, size, size)
    except Exception:
        return None


def cover_pixbuf(path, target_w, target_h):
    if not path or not os.path.isfile(path) or target_w <= 0 or target_h <= 0:
        return None
    try:
        pb = GdkPixbuf.Pixbuf.new_from_file(path)
        w, h = pb.get_width(), pb.get_height()
        if w <= 0 or h <= 0:
            return None
        scale = max(target_w / w, target_h / h)
        nw, nh = max(target_w, int(math.ceil(w * scale))), max(target_h, int(math.ceil(h * scale)))
        if (nw, nh) != (w, h):
            pb = pb.scale_simple(nw, nh, GdkPixbuf.InterpType.BILINEAR)
        x, y = (nw - target_w) // 2, (nh - target_h) // 2
        return pb.new_subpixbuf(x, y, target_w, target_h)
    except Exception:
        return None


def run_cmd(args, timeout=3):
    try:
        return subprocess.run(
            args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout
        )
    except Exception as exc:
        return subprocess.CompletedProcess(args, 1, "", str(exc))


def niri_output_geometry():
    """Return (geometry map, focused output name)."""
    mapping = {}
    focused = None
    try:
        outputs = json.loads(run_cmd(["niri", "msg", "-j", "outputs"]).stdout)
        for name, info in outputs.items():
            logical = info.get("logical") or {}
            keys = ("x", "y", "width", "height")
            if all(key in logical for key in keys):
                mapping[(logical["x"], logical["y"], logical["width"], logical["height"])] = name
            if info.get("focused"):
                focused = name
        if focused is None:
            fo = json.loads(run_cmd(["niri", "msg", "-j", "focused-output"]).stdout)
            focused = fo.get("name")
    except Exception:
        pass
    return mapping, focused


def wallpaper_for_output(output_name, width, height):
    images = {}
    default_image = None
    try:
        with open(SWAYLOCK_CONFIG) as handle:
            for line in handle:
                line = line.strip()
                if not line.startswith("image="):
                    continue
                value = line.split("=", 1)[1].strip()
                if ":" in value:
                    out, path = value.split(":", 1)
                    images[out] = path
                else:
                    default_image = value
    except Exception:
        pass
    candidates = []
    if output_name and output_name in images:
        candidates.append(images[output_name])
    if height > width:
        candidates.append(os.path.join(WALLPAPER_DIR, "aurora-swan-lock-side.png"))
    else:
        candidates.append(os.path.join(WALLPAPER_DIR, "aurora-swan-lock-main.png"))
    if default_image:
        candidates.append(default_image)
    candidates += [
        os.path.join(WALLPAPER_DIR, "aurora-swan-lock-main.png"),
        os.path.join(WALLPAPER_DIR, "aurora-swan-lock-side.png"),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def layout_name():
    try:
        text = open(NIRI_CONFIG).read()
        match = __import__("re").search(r'(?m)^\s*layout\s+"([^"]+)"', text)
        if match:
            first = match.group(1).split(",")[0].split("+")[0]
            return first.upper()
    except Exception:
        pass
    return ""


def initials_for(name):
    parts = [p for p in (name or "").replace("@", " ").split() if p]
    if not parts:
        return "?"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[1][0]).upper()


# ── PAM authentication ────────────────────────────────────────────────────────
PAM_SUCCESS = 0
PAM_PROMPT_ECHO_OFF = 1
PAM_PROMPT_ECHO_ON = 2
PAM_ERROR_MSG = 3
PAM_TEXT_INFO = 4

_libpam = None
_libc = None


class PamMessage(ctypes.Structure):
    _fields_ = [("msg_style", ctypes.c_int), ("msg", ctypes.c_char_p)]


class PamResponse(ctypes.Structure):
    _fields_ = [("resp", ctypes.c_char_p), ("resp_retcode", ctypes.c_int)]


ConvCallback = ctypes.CFUNCTYPE(
    ctypes.c_int,
    ctypes.c_int,
    ctypes.POINTER(ctypes.POINTER(PamMessage)),
    ctypes.POINTER(ctypes.POINTER(PamResponse)),
    ctypes.c_void_p,
)


class PamConv(ctypes.Structure):
    _fields_ = [("conv", ConvCallback), ("appdata_ptr", ctypes.c_void_p)]


def _load_pam():
    global _libpam, _libc
    if _libpam is not None:
        return True
    try:
        _libc = ctypes.CDLL("libc.so.6")
        _libc.calloc.argtypes = [ctypes.c_size_t, ctypes.c_size_t]
        _libc.calloc.restype = ctypes.c_void_p
        _libc.strdup.argtypes = [ctypes.c_char_p]
        _libc.strdup.restype = ctypes.c_void_p
        _libc.free.argtypes = [ctypes.c_void_p]
        _libc.free.restype = None

        lib = ctypes.CDLL("libpam.so.0")
        lib.pam_start.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.POINTER(PamConv),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        lib.pam_start.restype = ctypes.c_int
        lib.pam_authenticate.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.pam_authenticate.restype = ctypes.c_int
        lib.pam_acct_mgmt.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.pam_acct_mgmt.restype = ctypes.c_int
        lib.pam_end.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.pam_end.restype = ctypes.c_int
        _libpam = lib
        return True
    except Exception as exc:
        print(f"niri-lock: PAM load failed: {exc}", file=sys.stderr)
        return False


def authenticate(username, password):
    """Authenticate username/password through the swaylock PAM service."""
    if not _load_pam():
        return False, "Authentication service unavailable"
    user_bytes = username.encode()
    pass_bytes = password.encode()

    def conversation(num_msg, msg_ptr, resp_ptr, _appdata):
        try:
            size = num_msg if num_msg > 0 else 1
            raw = _libc.calloc(size, ctypes.sizeof(PamResponse))
            if not raw:
                return 19  # PAM_CONV_ERR
            responses = ctypes.cast(raw, ctypes.POINTER(PamResponse))
            for index in range(num_msg):
                message = msg_ptr[index].contents
                style = message.msg_style
                responses[index].resp = None
                responses[index].resp_retcode = 0
                if style == PAM_PROMPT_ECHO_OFF:
                    responses[index].resp = ctypes.cast(
                        _libc.strdup(pass_bytes), ctypes.c_char_p
                    )
                elif style == PAM_PROMPT_ECHO_ON:
                    responses[index].resp = ctypes.cast(
                        _libc.strdup(user_bytes), ctypes.c_char_p
                    )
            resp_ptr[0] = responses
            return PAM_SUCCESS
        except Exception:
            return 19

    callback = ConvCallback(conversation)
    conv = PamConv(callback, None)
    handle = ctypes.c_void_p()
    try:
        rc = _libpam.pam_start(b"swaylock", user_bytes, ctypes.byref(conv), ctypes.byref(handle))
        if rc != PAM_SUCCESS:
            return False, "Authentication service unavailable"
        try:
            rc = _libpam.pam_authenticate(handle, 0)
            if rc == PAM_SUCCESS:
                rc = _libpam.pam_acct_mgmt(handle, 0)
        finally:
            _libpam.pam_end(handle, rc)
    except Exception as exc:
        print(f"niri-lock: PAM error: {exc}", file=sys.stderr)
        return False, "Authentication service unavailable"

    if rc == PAM_SUCCESS:
        return True, ""
    if rc == 7:  # PAM_AUTH_ERR
        return False, "Incorrect password"
    if rc == 11:  # PAM_MAXTRIES
        return False, "Too many attempts"
    if rc == 9:  # PAM_AUTHINFO_UNAVAIL
        return False, "Authentication service unavailable"
    return False, "Unable to unlock"


# ── avatar ────────────────────────────────────────────────────────────────────
def rounded_rect(cr, x, y, w, h, r):
    r = min(r, w / 2.0, h / 2.0)
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


class LockAvatar(Gtk.DrawingArea):
    def __init__(self, size=88, radius=22):
        super().__init__()
        self.size = size
        self.radius = radius
        self.pixbuf = None
        self.initials = "?"
        self.set_size_request(size, size)
        self.set_halign(Gtk.Align.CENTER)
        self.connect("draw", self._draw)

    def set_pixbuf(self, pixbuf):
        self.pixbuf = pixbuf
        self.queue_draw()

    def set_initials(self, initials):
        self.initials = initials or "?"
        self.queue_draw()

    def _draw(self, _widget, cr):
        size = self.size
        radius = self.radius
        rounded_rect(cr, 0, 0, size, size, radius)
        cr.set_source_rgba(0.07, 0.07, 0.07, 0.72)
        cr.fill_preserve()
        cr.save()
        cr.clip()
        if self.pixbuf is not None:
            Gdk.cairo_set_source_pixbuf(
                cr,
                self.pixbuf,
                (size - self.pixbuf.get_width()) / 2.0,
                (size - self.pixbuf.get_height()) / 2.0,
            )
            cr.paint()
        else:
            cr.set_source_rgba(0.92, 0.92, 0.92, 0.92)
            cr.select_font_face("Inter", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            cr.set_font_size(size * 0.34)
            ext = cr.text_extents(self.initials)
            cr.move_to(
                size / 2.0 - ext.width / 2.0 - ext.x_bearing,
                size / 2.0 - ext.height / 2.0 - ext.y_bearing,
            )
            cr.show_text(self.initials)
        cr.restore()
        rounded_rect(cr, 0.75, 0.75, size - 1.5, size - 1.5, radius - 0.75)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.16)
        cr.set_line_width(1.5)
        cr.stroke()
        return False


# ── application ───────────────────────────────────────────────────────────────
class LockApp:
    def __init__(self, config):
        self.config = config
        self.closing = False
        self.failed_attempts = 0
        self.windows = []
        self.primary = None
        try:
            self.username = pwd.getpwuid(os.getuid()).pw_name
        except Exception:
            self.username = os.environ.get("USER", "user")
        self.display_name, self.handle = load_user()
        self.avatar_pixbuf = load_avatar_pixbuf(124)
        self.initials = initials_for(self.display_name or self.username)
        self.layout = layout_name()
        self.image_map, self.focused_output = niri_output_geometry()

    def build(self):
        display = Gdk.Display.get_default()
        if display is None:
            raise RuntimeError("no Wayland display")
        count = display.get_n_monitors()
        monitors = []
        primary_index = 0
        for index in range(count):
            monitor = display.get_monitor(index)
            geo = monitor.get_geometry()
            output_name = self.image_map.get((geo.x, geo.y, geo.width, geo.height), "")
            if self.focused_output and output_name == self.focused_output:
                primary_index = index
            monitors.append((monitor, output_name, geo))
        for index, (monitor, output_name, geo) in enumerate(monitors):
            primary = index == primary_index
            bg_path = wallpaper_for_output(output_name, geo.width, geo.height)
            window = LockWindow(self, monitor, geo, output_name, primary, bg_path)
            window.build(bg_path)
            self.windows.append(window)
        if self.primary is None and self.windows:
            self.primary = self.windows[primary_index] if primary_index < len(self.windows) else self.windows[0]
        for window in self.windows:
            window.show_all()
        for window in self.windows:
            window.play_intro()
        if self.primary is not None:
            self.primary.focus_entry_later()

    def unlock_success(self):
        if self.closing:
            return
        self.closing = True
        for window in self.windows:
            window.set_sensitive(False)
            if window.content_root is not None:
                fade_out(window.content_root, duration=230, easing=ease_in_cubic)
            if window.power_wrap is not None:
                fade_out(window.power_wrap, duration=180, easing=ease_in_cubic)
        delayed(260, self._finish_close)

    def _finish_close(self):
        self._destroy_windows()
        Gtk.main_quit()
        return False

    def quit_now(self):
        if self.closing:
            return False
        self.closing = True
        self._destroy_windows()
        Gtk.main_quit()
        return False

    def _destroy_windows(self):
        for window in list(self.windows):
            try:
                window.destroy()
            except Exception:
                pass
        self.windows = []


class LockWindow(Gtk.Window):
    def __init__(self, app, monitor, geometry, output_name, primary, bg_path):
        super().__init__(title="Lock Screen" if primary else "Lock Screen Secondary")
        self.app = app
        self.config = app.config
        self.monitor = monitor
        self.geometry = geometry
        self.output_name = output_name
        self.primary = primary
        self.bg_path = bg_path
        self.closing = False
        self.busy = False
        self.menu_open = False
        self.caps_on = False
        self._alive = True
        self._clock_source = None
        self._shake_anim = None
        self.content_root = None
        self.clock_box = None
        self.login_box = None
        self.entry = None
        self.unlock_button = None
        self.error_label = None
        self.caps_label = None
        self.failed_label = None
        self.clock_label = None
        self.date_label = None
        self.power_wrap = None
        self.power_button = None
        self.menu_revealer = None
        self.menu_box = None
        self._menu_anim = None
        self._keymap_handler = None

        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_app_paintable(True)
        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None and screen.is_composited():
            self.set_visual(visual)
        self.set_name("niri-lock" if primary else "niri-lock-secondary")
        self.set_size_request(geometry.width, geometry.height)
        self.connect("key-press-event", self.on_key_press)
        self.connect("button-press-event", self.on_click)
        self.connect("destroy", self._on_destroy)

        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_namespace(self, "niri-lock" if primary else "niri-lock-secondary")
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
        for edge in (
            GtkLayerShell.Edge.TOP,
            GtkLayerShell.Edge.BOTTOM,
            GtkLayerShell.Edge.LEFT,
            GtkLayerShell.Edge.RIGHT,
        ):
            GtkLayerShell.set_anchor(self, edge, True)
        GtkLayerShell.set_exclusive_zone(self, -1)
        keyboard_mode = (
            GtkLayerShell.KeyboardMode.EXCLUSIVE
            if primary
            else GtkLayerShell.KeyboardMode.NONE
        )
        GtkLayerShell.set_keyboard_mode(self, keyboard_mode)
        if monitor is not None:
            GtkLayerShell.set_monitor(self, monitor)

    # ── build UI ──────────────────────────────────────────────────────────
    def build(self, bg_path):
        outer = Gtk.Overlay()
        outer.set_hexpand(True)
        outer.set_vexpand(True)

        main_overlay = Gtk.Overlay()
        main_overlay.set_hexpand(True)
        main_overlay.set_vexpand(True)

        pixbuf = cover_pixbuf(bg_path, self.geometry.width, self.geometry.height)
        if pixbuf is not None:
            wallpaper = Gtk.Image.new_from_pixbuf(pixbuf)
            wallpaper.set_hexpand(True)
            wallpaper.set_vexpand(True)
            wallpaper.get_style_context().add_class("lock-wallpaper")
            main_overlay.add(wallpaper)
        else:
            fallback = Gtk.Box()
            fallback.set_hexpand(True)
            fallback.set_vexpand(True)
            fallback.get_style_context().add_class("lock-wallpaper")
            main_overlay.add(fallback)

        tint = Gtk.Box()
        tint.set_hexpand(True)
        tint.set_vexpand(True)
        tint.get_style_context().add_class("lock-tint")
        tint.set_opacity(self.config["dim"])
        main_overlay.add_overlay(tint)

        self.content_root = self.build_content()
        main_overlay.add_overlay(self.content_root)
        outer.add(main_overlay)

        if self.primary:
            self.power_wrap = self.build_power_menu()
            outer.add_overlay(self.power_wrap)

        self.add(outer)

        if self.primary:
            keymap = Gdk.Keymap.get_for_display(self.get_display())
            if keymap is not None:
                try:
                    self._keymap_handler = keymap.connect("state-changed", self._on_keymap_state)
                except Exception:
                    self._keymap_handler = None
            self._poll_caps()

        self.update_clock()
        self._clock_source = GLib.timeout_add(1000, self._tick_clock)

    def build_content(self):
        geo = self.geometry
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        root.get_style_context().add_class("lock-content")
        root.set_hexpand(True)
        root.set_vexpand(True)
        root.set_margin_start(48)
        root.set_margin_end(48)
        root.set_margin_top(28)
        root.set_margin_bottom(24)

        topbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        topbar.set_hexpand(True)
        badge = Gtk.Label(label="\uf023  LOCKED")
        badge.get_style_context().add_class("lock-badge")
        badge.set_halign(Gtk.Align.START)
        topbar.pack_start(badge, False, False, 0)
        root.pack_start(topbar, False, False, 0)

        self.clock_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.clock_box.set_halign(Gtk.Align.CENTER)
        self.clock_box.set_margin_top(max(36, geo.height // 12))
        self.clock_label = Gtk.Label(label="--:--")
        self.clock_label.get_style_context().add_class("lock-clock")
        self.clock_label.set_halign(Gtk.Align.CENTER)
        self.date_label = Gtk.Label(label="")
        self.date_label.get_style_context().add_class("lock-date")
        self.date_label.set_halign(Gtk.Align.CENTER)
        self.clock_box.pack_start(self.clock_label, False, False, 0)
        self.clock_box.pack_start(self.date_label, False, False, 0)
        root.pack_start(self.clock_box, False, False, 0)

        center_slot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        center_slot.set_halign(Gtk.Align.CENTER)
        center_slot.set_valign(Gtk.Align.CENTER)
        center_slot.set_vexpand(True)

        self.login_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.login_box.set_halign(Gtk.Align.CENTER)
        self.login_box.get_style_context().add_class("lock-login")

        avatar = LockAvatar(size=124, radius=30)
        if self.app.avatar_pixbuf is not None:
            avatar.set_pixbuf(self.app.avatar_pixbuf)
        avatar.set_initials(self.app.initials)
        avatar.set_halign(Gtk.Align.CENTER)
        self.login_box.pack_start(avatar, False, False, 0)

        name_label = Gtk.Label(label=self.app.display_name)
        name_label.get_style_context().add_class("lock-user-name")
        name_label.set_halign(Gtk.Align.CENTER)
        name_label.set_justify(Gtk.Align.CENTER)
        name_label.set_xalign(0.5)
        self.login_box.pack_start(name_label, False, False, 0)

        handle_label = Gtk.Label(label=self.app.handle)
        handle_label.get_style_context().add_class("lock-user-handle")
        handle_label.set_halign(Gtk.Align.CENTER)
        handle_label.set_justify(Gtk.Align.CENTER)
        handle_label.set_xalign(0.5)
        self.login_box.pack_start(handle_label, False, False, 0)

        if self.primary:
            status_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            status_box.set_halign(Gtk.Align.CENTER)
            status_box.set_margin_top(4)

            self.error_label = Gtk.Label(label="")
            self.error_label.get_style_context().add_class("lock-error")
            self.error_label.set_halign(Gtk.Align.CENTER)
            self.error_label.set_justify(Gtk.Align.CENTER)
            self.error_label.set_xalign(0.5)
            self.error_label.set_no_show_all(True)
            self.error_label.hide()
            status_box.pack_start(self.error_label, False, False, 0)

            self.failed_label = Gtk.Label(label="")
            self.failed_label.get_style_context().add_class("lock-failed")
            self.failed_label.set_halign(Gtk.Align.CENTER)
            self.failed_label.set_justify(Gtk.Align.CENTER)
            self.failed_label.set_xalign(0.5)
            self.failed_label.set_no_show_all(True)
            self.failed_label.hide()
            status_box.pack_start(self.failed_label, False, False, 0)

            self.caps_label = Gtk.Label(label="Caps Lock is on")
            self.caps_label.get_style_context().add_class("lock-caps")
            self.caps_label.set_halign(Gtk.Align.CENTER)
            self.caps_label.set_justify(Gtk.Align.CENTER)
            self.caps_label.set_xalign(0.5)
            self.caps_label.set_no_show_all(True)
            self.caps_label.hide()
            status_box.pack_start(self.caps_label, False, False, 0)

            self.login_box.pack_start(status_box, False, False, 0)

            form = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            form.set_halign(Gtk.Align.CENTER)
            form.set_margin_top(6)

            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.set_halign(Gtk.Align.CENTER)

            self.entry = Gtk.Entry()
            self.entry.get_style_context().add_class("lock-password")
            self.entry.set_placeholder_text("Password")
            self.entry.set_visibility(False)
            self.entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
            self.entry.set_width_chars(28)
            self.entry.set_size_request(330, -1)
            self.entry.connect("key-press-event", self.on_entry_key)
            self.entry.connect("key-release-event", self._schedule_caps)
            self.entry.connect("focus-in-event", self.on_entry_focus)
            row.pack_start(self.entry, False, False, 0)

            self.unlock_button = Gtk.Button()
            self.unlock_button.get_style_context().add_class("lock-submit")
            self.unlock_button.set_relief(Gtk.ReliefStyle.NONE)
            self.unlock_button.set_tooltip_text("Unlock")
            self.unlock_button.set_size_request(48, -1)
            arrow = Gtk.Label(label="\uf061")
            arrow.get_style_context().add_class("lock-submit-icon")
            self.unlock_button.add(arrow)
            self.unlock_button.connect("clicked", lambda _b: self.submit())
            row.pack_start(self.unlock_button, False, False, 0)

            form.pack_start(row, False, False, 0)
            self.login_box.pack_start(form, False, False, 0)
        else:
            status = Gtk.Label(label="\uf023  Locked")
            status.get_style_context().add_class("lock-secondary-status")
            status.set_halign(Gtk.Align.CENTER)
            status.set_margin_top(12)
            self.login_box.pack_start(status, False, False, 0)

        center_slot.pack_start(self.login_box, False, False, 0)
        root.pack_start(center_slot, True, True, 0)

        bottom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        bottom.set_hexpand(True)
        if self.app.layout:
            layout_badge = Gtk.Label(label=self.app.layout)
            layout_badge.get_style_context().add_class("lock-layout")
            bottom.pack_start(layout_badge, False, False, 0)
        hint_text = "Enter to unlock  ·  Esc clears" if self.primary else "Session locked"
        hint = Gtk.Label(label=hint_text)
        hint.get_style_context().add_class("lock-hint")
        hint.set_halign(Gtk.Align.END)
        bottom.pack_end(hint, False, False, 0)
        root.pack_end(bottom, False, False, 0)
        return root

    def build_power_menu(self):
        wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        wrap.set_halign(Gtk.Align.END)
        wrap.set_valign(Gtk.Align.START)
        wrap.set_margin_top(26)
        wrap.set_margin_end(30)

        self.power_button = Gtk.Button()
        self.power_button.get_style_context().add_class("lock-power-button")
        self.power_button.set_relief(Gtk.ReliefStyle.NONE)
        self.power_button.set_tooltip_text("Session menu")
        icon = Gtk.Label(label="\uf011")
        icon.get_style_context().add_class("lock-power-icon")
        self.power_button.add(icon)
        self.power_button.connect("clicked", lambda _b: self.toggle_power_menu())
        wrap.pack_start(self.power_button, False, False, 0)

        self.menu_revealer = Gtk.Revealer()
        self.menu_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        self.menu_revealer.set_transition_duration(210)
        self.menu_revealer.set_reveal_child(False)
        self.menu_revealer.set_halign(Gtk.Align.END)
        wrap.pack_start(self.menu_revealer, False, False, 0)

        self.menu_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.menu_box.get_style_context().add_class("lock-menu")
        self.menu_box.set_opacity(0.0)

        title = Gtk.Label(label="SESSION")
        title.get_style_context().add_class("lock-menu-title")
        title.set_halign(Gtk.Align.START)
        self.menu_box.pack_start(title, False, False, 0)

        for label, glyph, callback in (
            ("Suspend", "\uf186", self.action_suspend),
            ("Restart", "\uf021", self.action_restart),
            ("Shut down", "\uf011", self.action_shutdown),
        ):
            button = Gtk.Button()
            button.get_style_context().add_class("lock-menu-item")
            button.set_relief(Gtk.ReliefStyle.NONE)
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row.set_size_request(178, -1)
            icon_label = Gtk.Label(label=glyph)
            icon_label.get_style_context().add_class("lock-menu-icon")
            icon_label.set_halign(Gtk.Align.CENTER)
            text_label = Gtk.Label(label=label)
            text_label.get_style_context().add_class("lock-menu-label")
            text_label.set_halign(Gtk.Align.START)
            text_label.set_hexpand(True)
            row.pack_start(icon_label, False, False, 0)
            row.pack_start(text_label, True, True, 0)
            button.add(row)
            button.connect("clicked", lambda _b, cb=callback: cb())
            self.menu_box.pack_start(button, False, False, 0)

        self.menu_revealer.add(self.menu_box)
        return wrap

    # ── clock / caps ──────────────────────────────────────────────────────
    def _tick_clock(self):
        if not self._alive:
            return False
        self.update_clock()
        return True

    def update_clock(self):
        now = time.localtime()
        tm = time.struct_time(now)
        if self.config.get("clock_24h", True):
            fmt = "%H:%M:%S" if self.config.get("show_seconds") else "%H:%M"
            text = time.strftime(fmt, tm)
        else:
            fmt = "%I:%M:%S %p" if self.config.get("show_seconds") else "%I:%M %p"
            text = time.strftime(fmt, tm)
            if text.startswith("0"):
                text = text[1:]
        if self.clock_label is not None:
            self.clock_label.set_text(text)
        if self.date_label is not None:
            self.date_label.set_text(
                time.strftime("%A", tm) + f", {now.tm_mday} " + time.strftime("%B %Y", tm)
            )

    def _on_keymap_state(self, *_args):
        self._poll_caps()

    def _schedule_caps(self, *_args):
        GLib.timeout_add(12, self._poll_caps_once)
        return False

    def _poll_caps_once(self):
        self._poll_caps()
        return False

    def _poll_caps(self):
        if not self.primary or self.caps_label is None:
            return
        caps = False
        try:
            keymap = Gdk.Keymap.get_for_display(self.get_display())
            if keymap is not None:
                caps = bool(keymap.get_caps_lock_state())
        except Exception:
            pass
        if caps == self.caps_on:
            return
        self.caps_on = caps
        if caps:
            self.caps_label.show()
            fade_in(self.caps_label, duration=180, easing=ease_out_quint)
        else:
            def _hide():
                if not self.caps_on and self.caps_label is not None:
                    self.caps_label.hide()
            fade_out(self.caps_label, duration=140, on_done=_hide)

    # ── animations ────────────────────────────────────────────────────────
    def play_intro(self):
        slide_fade_in(self.clock_box, offset=22, duration=460, delay=20, easing=ease_out_quint)
        slide_fade_in(self.login_box, offset=26, duration=440, delay=130, easing=ease_out_quint)
        if self.power_wrap is not None:
            self.power_wrap.set_opacity(0.0)
            fade_in(self.power_wrap, duration=380, delay=230, easing=ease_out_quint)

    def focus_entry_later(self):
        if self.entry is None:
            return
        def _focus():
            if self._alive and self.entry is not None and not self.app.closing:
                self.entry.grab_focus()
                self._poll_caps()
            return False
        delayed(170, _focus)

    # ── power menu ────────────────────────────────────────────────────────
    def _cancel_menu_anim(self):
        if self._menu_anim is not None:
            try:
                self._menu_anim.cancel()
            except Exception:
                pass
            self._menu_anim = None

    def toggle_power_menu(self):
        if self.menu_open:
            self.close_power_menu()
        else:
            self._cancel_menu_anim()
            self.menu_open = True
            self.power_button.get_style_context().add_class("active")
            self.menu_box.set_opacity(0.0)
            self.menu_revealer.set_reveal_child(True)
            self._menu_anim = fade_in(
                self.menu_box, duration=220, easing=ease_out_quint
            )

    def close_power_menu(self):
        if not self.menu_open:
            return
        self._cancel_menu_anim()
        self.menu_open = False
        if self.power_button is not None:
            self.power_button.get_style_context().remove_class("active")
        if self.menu_revealer is not None:
            self.menu_revealer.set_reveal_child(False)

        def _collapse():
            if not self.menu_open and self.menu_box is not None:
                self.menu_box.set_opacity(0.0)
            self._menu_anim = None

        if self.menu_box is not None:
            self._menu_anim = fade_out(
                self.menu_box, duration=190, easing=ease_in_cubic, on_done=_collapse
            )

    def _run_power(self, command, notice):
        self.close_power_menu()
        self.show_error(notice)
        try:
            subprocess.Popen(
                ["systemctl", command],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except Exception:
            pass

    def action_suspend(self):
        self._run_power("suspend", "Suspending…")

    def action_restart(self):
        self._run_power("reboot", "Restarting…")

    def action_shutdown(self):
        self._run_power("poweroff", "Shutting down…")

    # ── input / authentication ────────────────────────────────────────────
    def on_click(self, _widget, _event):
        if self.primary:
            if self.entry is not None and not self.busy:
                self.entry.grab_focus()
        return False

    def on_entry_focus(self, *_args):
        if self.menu_open:
            self.close_power_menu()
        self._poll_caps()
        return False

    def on_entry_key(self, _widget, event):
        if event.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self.submit()
            return True
        if event.keyval == Gdk.KEY_Escape:
            return False
        self._schedule_caps()
        return False

    def on_key_press(self, _widget, event):
        if not self.primary:
            return False
        state = event.state
        if event.keyval == Gdk.KEY_Escape:
            if self.menu_open:
                self.close_power_menu()
            elif self.entry is not None and self.entry.get_text():
                self.entry.set_text("")
                self.show_error("")
            return True
        if self.entry is not None and not self.entry.has_focus():
            modifiers = state & (
                Gdk.ModifierType.CONTROL_MASK
                | Gdk.ModifierType.MOD1_MASK
                | Gdk.ModifierType.SUPER_MASK
            )
            if modifiers:
                return False
            if event.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
                self.submit()
                return True
            if self.busy:
                return True
            code = Gdk.keyval_to_unicode(event.keyval)
            if code:
                char = chr(code)
                if char.isprintable():
                    if self.menu_open:
                        self.close_power_menu()
                    self.entry.grab_focus()
                    self.entry.set_text(self.entry.get_text() + char)
                    self.entry.set_position(-1)
                    return True
        self._schedule_caps()
        return False

    def show_error(self, text, shake=False):
        if self.error_label is None:
            return
        self.error_label.set_text(text or "")
        if text:
            self.error_label.show()
            self.error_label.set_opacity(0.35)
            fade_in(self.error_label, duration=210, from_opacity=0.35, easing=ease_out_quint)
        else:
            self.error_label.hide()
            self.error_label.set_opacity(1.0)
        if shake:
            self.shake_entry()

    def shake_entry(self):
        if self.entry is None:
            return
        if self._shake_anim is not None:
            try:
                self._shake_anim.cancel()
            except Exception:
                pass

        def _update(p, raw):
            offset = int(round(math.sin(raw * math.pi * 6.0) * (1.0 - raw) * 11.0))
            self.entry.set_margin_start(max(0, offset))
            self.entry.set_margin_end(max(0, -offset))

        def _done():
            if self.entry is not None:
                self.entry.set_margin_start(0)
                self.entry.set_margin_end(0)
            self._shake_anim = None

        self._shake_anim = animate(380, _update, on_done=_done, easing=ease_out_cubic)

    def update_failed_label(self):
        if self.failed_label is None:
            return
        if self.config.get("show_failed", True) and self.app.failed_attempts > 0:
            self.failed_label.set_text(f"Failed attempts: {self.app.failed_attempts}")
            self.failed_label.show()
            self.failed_label.set_opacity(0.35)
            fade_in(self.failed_label, duration=210, from_opacity=0.35, easing=ease_out_quint)
        else:
            self.failed_label.set_text("")
            self.failed_label.hide()

    def submit(self):
        if self.busy or self.app.closing or self.entry is None:
            return
        password = self.entry.get_text()
        if not password:
            self.show_error("Enter your password", shake=True)
            return
        self.entry.set_text("")
        self.busy = True
        self.close_power_menu()
        self.entry.set_sensitive(False)
        if self.unlock_button is not None:
            self.unlock_button.set_sensitive(False)
        self.show_error("Checking…")
        username = self.app.username

        def worker():
            ok, message = authenticate(username, password)
            GLib.idle_add(self._on_auth_result, ok, message)

        threading.Thread(target=worker, daemon=True).start()

    def _on_auth_result(self, ok, message):
        if self.app.closing:
            return False
        if ok:
            self.app.failed_attempts = 0
            self.show_error("")
            self.app.unlock_success()
            return False
        self.app.failed_attempts += 1
        self.busy = False
        if self.entry is not None:
            self.entry.set_sensitive(True)
            self.entry.grab_focus()
        if self.unlock_button is not None:
            self.unlock_button.set_sensitive(True)
        self.show_error(message or "Incorrect password", shake=True)
        self.update_failed_label()
        self._poll_caps()
        return False

    def _on_destroy(self, *_args):
        self._alive = False
        if self._clock_source is not None:
            try:
                GLib.source_remove(self._clock_source)
            except Exception:
                pass
            self._clock_source = None


def acquire_instance():
    try:
        handle = open(LOCKFILE, "w")
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except Exception:
        return None


def main():
    lock_handle = acquire_instance()
    if lock_handle is None:
        return 0
    try:
        with open(PIDFILE, "w") as handle:
            handle.write(str(os.getpid()))
    except Exception:
        pass

    provider = Gtk.CssProvider()
    try:
        provider.load_from_path(STYLE_PATH)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_USER + 2
        )
    except Exception as exc:
        print(f"niri-lock: CSS: {exc}", file=sys.stderr)

    app = LockApp(load_lock_config())

    def _sigterm(*_args):
        GLib.idle_add(app.quit_now)

    signal.signal(signal.SIGTERM, _sigterm)
    signal.signal(signal.SIGINT, _sigterm)

    try:
        app.build()
    except Exception as exc:
        print(f"niri-lock: failed to start: {exc}", file=sys.stderr)
        try:
            os.unlink(PIDFILE)
        except OSError:
            pass
        return 1
    try:
        Gtk.main()
    finally:
        try:
            os.unlink(PIDFILE)
        except OSError:
            pass
        try:
            lock_handle.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
