#!/usr/bin/env python3
"""duckshell — cursor-parallax wallpaper renderer (GTK4 layer-shell background)."""
import math
import os
import sys
import time

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Gtk4LayerShell", "1.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Graphene, Gtk, Gtk4LayerShell

HOME = os.path.expanduser("~")
CURRENT_MAIN = os.path.join(HOME, ".config/niri/.current-wallpaper-main")
CURRENT_SIDE = os.path.join(HOME, ".config/niri/.current-wallpaper-side")
DEFAULT_MAIN = os.path.join(HOME, ".config/niri/wallpapers/aurora-swan-main.png")
DEFAULT_SIDE = os.path.join(HOME, ".config/niri/wallpapers/aurora-swan-side.png")
OVERSCAN = 24
MAX_X = 16.0
MAX_Y = 10.0


def cover_pixbuf(path, width, height):
    try:
        source = GdkPixbuf.Pixbuf.new_from_file(path)
    except Exception:
        return None
    sw, sh = source.get_width(), source.get_height()
    if sw <= 0 or sh <= 0:
        return None
    scale = max(width / sw, height / sh)
    new_w = max(width, int(math.ceil(sw * scale)))
    new_h = max(height, int(math.ceil(sh * scale)))
    try:
        scaled = source.scale_simple(new_w, new_h, GdkPixbuf.InterpType.BILINEAR)
        off_x = max(0, (new_w - width) // 2)
        off_y = max(0, (new_h - height) // 2)
        return scaled.new_subpixbuf(off_x, off_y, width, height)
    except Exception:
        return None


def read_path(path, fallback):
    try:
        with open(path, encoding="utf-8") as handle:
            value = handle.read().strip()
    except OSError:
        value = ""
    if value and os.path.isfile(value):
        return value
    return fallback


class WallpaperSurface(Gtk.Widget):
    def __init__(self, texture):
        super().__init__()
        self.texture = texture
        self.dx = 0.0
        self.dy = 0.0
        self.target = (0.0, 0.0)
        self.cur = (0.0, 0.0)
        self.source_id = None
        self.last_time = 0.0
        self.set_hexpand(True)
        self.set_vexpand(True)

    def set_texture(self, texture):
        self.texture = texture
        self.queue_draw()

    def on_motion(self, x, y):
        w = max(1.0, self.get_width())
        h = max(1.0, self.get_height())
        nx = max(-1.0, min(1.0, (x - w / 2.0) / (w / 2.0)))
        ny = max(-1.0, min(1.0, (y - h / 2.0) / (h / 2.0)))
        # Background moves opposite the pointer for depth.
        self.set_target(-nx * MAX_X, -ny * MAX_Y)

    def on_leave(self):
        self.set_target(0.0, 0.0)

    def set_target(self, dx, dy):
        self.target = (dx, dy)
        if self.source_id is None:
            self.last_time = time.monotonic()
            self.source_id = GLib.timeout_add(16, self._step)

    def _step(self):
        now = time.monotonic()
        dt = min(0.05, max(0.0, now - self.last_time))
        self.last_time = now
        tx, ty = self.target
        cx, cy = self.cur
        factor = 1.0 - math.exp(-dt / 0.10)
        nx = cx + (tx - cx) * factor
        ny = cy + (ty - cy) * factor
        if abs(tx - nx) < 0.02 and abs(ty - ny) < 0.02:
            self.cur = (tx, ty)
            self.dx, self.dy = tx, ty
            self.queue_draw()
            self.source_id = None
            return False
        self.cur = (nx, ny)
        self.dx, self.dy = nx, ny
        self.queue_draw()
        return True

    def do_snapshot(self, snapshot):
        w = float(self.get_width())
        h = float(self.get_height())
        if w <= 0 or h <= 0:
            return
        snapshot.append_color(Gdk.RGBA(0.04, 0.04, 0.04, 1.0), Graphene.Rect().init(0, 0, w, h))
        if self.texture is None:
            return
        x = -OVERSCAN + self.dx
        y = -OVERSCAN + self.dy
        bounds = Graphene.Rect().init(x, y, w + 2.0 * OVERSCAN, h + 2.0 * OVERSCAN)
        snapshot.append_texture(self.texture, bounds)


class WallpaperWindow(Gtk.ApplicationWindow):
    def __init__(self, app, monitor, output_name, side_path):
        super().__init__(application=app, title=f"Wallpaper {output_name}")
        self.output_name = output_name
        self.side_path = side_path
        self.set_decorated(False)

        geo = monitor.get_geometry()
        self.width = geo.width
        self.height = geo.height
        self.set_default_size(self.width, self.height)
        canvas_w = geo.width + 2 * OVERSCAN
        canvas_h = geo.height + 2 * OVERSCAN
        initial = side_path if output_name == "HDMI-A-1" else read_path(CURRENT_MAIN, DEFAULT_MAIN)
        self.surface = WallpaperSurface(self.load_texture(initial, canvas_w, canvas_h))
        self.set_child(self.surface)

        Gtk4LayerShell.init_for_window(self)
        Gtk4LayerShell.set_namespace(self, "wallpaper-parallax")
        Gtk4LayerShell.set_layer(self, Gtk4LayerShell.Layer.BACKGROUND)
        for edge in (
            Gtk4LayerShell.Edge.TOP,
            Gtk4LayerShell.Edge.BOTTOM,
            Gtk4LayerShell.Edge.LEFT,
            Gtk4LayerShell.Edge.RIGHT,
        ):
            Gtk4LayerShell.set_anchor(self, edge, True)
        Gtk4LayerShell.set_exclusive_zone(self, -1)
        Gtk4LayerShell.set_keyboard_mode(self, Gtk4LayerShell.KeyboardMode.NONE)
        Gtk4LayerShell.set_monitor(self, monitor)

        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self.on_motion)
        motion.connect("leave", self.on_leave)
        self.add_controller(motion)
        self.connect("map", self.on_map)

    def on_map(self, _window):
        # Niri shows the desktop pointer over background surfaces; clear cursor chrome.
        try:
            self.set_cursor_from_name("default")
        except Exception:
            pass

    def load_texture(self, path, width, height):
        pixbuf = cover_pixbuf(path, width, height)
        if pixbuf is None:
            return None
        return Gdk.Texture.new_for_pixbuf(pixbuf)

    def on_motion(self, _controller, x, y):
        self.surface.on_motion(x, y)

    def on_leave(self, _controller):
        self.surface.on_leave()

    def reload(self, path):
        texture = self.load_texture(path, self.width + 2 * OVERSCAN, self.height + 2 * OVERSCAN)
        if texture is not None:
            self.surface.set_texture(texture)


class WallpaperApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="com.duckshell.WallpaperParallax", flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.windows = []
        self.paths = {}
        self.reload_source = None

    def do_activate(self):
        if self.windows:
            return
        display = Gdk.Display.get_default()
        monitors = display.get_monitors()
        main_path = read_path(CURRENT_MAIN, DEFAULT_MAIN)
        side_path = read_path(CURRENT_SIDE, DEFAULT_SIDE)
        self.paths = {"main": main_path, "side": side_path}
        for index in range(monitors.get_n_items()):
            monitor = monitors.get_item(index)
            connector = monitor.get_connector() or f"output-{index}"
            window = WallpaperWindow(self, monitor, connector, side_path)
            self.windows.append(window)
            window.present()
        self.reload_source = GLib.timeout_add(700, self.poll_wallpapers)

    def poll_wallpapers(self):
        main_path = read_path(CURRENT_MAIN, DEFAULT_MAIN)
        side_path = read_path(CURRENT_SIDE, DEFAULT_SIDE)
        if main_path != self.paths.get("main") or side_path != self.paths.get("side"):
            self.paths = {"main": main_path, "side": side_path}
            for window in self.windows:
                path = side_path if window.output_name == "HDMI-A-1" else main_path
                window.reload(path)
        return True


def main():
    GLib.set_prgname("niri-wallpaper")
    GLib.set_application_name("Wallpaper")
    return WallpaperApp().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
