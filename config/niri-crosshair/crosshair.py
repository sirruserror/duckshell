#!/usr/bin/env python3
"""duckshell — built-in gaming crosshair overlay (click-through layer shell)."""
import fcntl
import json
import os
import signal
import subprocess
import sys
import time

os.environ.setdefault("GDK_BACKEND", "wayland")

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GtkLayerShell", "0.1")

from gi.repository import Gdk, GLib, Gtk, GtkLayerShell

HOME = os.path.expanduser("~")
sys.path.insert(0, os.path.join(HOME, ".config/niri-crosshair"))
import crosshair_common as xhair  # noqa: E402

WINDOW_SIZE = 260


def run_cmd(args, timeout=2):
    try:
        return subprocess.run(
            args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout
        )
    except Exception as exc:
        return subprocess.CompletedProcess(args, 1, "", str(exc))


def focused_output_info():
    """Return (output_name, GDK monitor) for niri's focused output."""
    display = Gdk.Display.get_default()
    if display is None:
        return "", None
    try:
        focused = json.loads(run_cmd(["niri", "msg", "-j", "focused-output"]).stdout)
        name = focused.get("name", "")
        logical = focused.get("logical") or {}
        target = (logical.get("x"), logical.get("y"), logical.get("width"), logical.get("height"))
        for index in range(display.get_n_monitors()):
            monitor = display.get_monitor(index)
            geo = monitor.get_geometry()
            if (geo.x, geo.y, geo.width, geo.height) == target:
                return name, monitor
        return name, None
    except Exception:
        return "", display.get_primary_monitor() or display.get_monitor(0)


class CrosshairWindow(Gtk.Window):
    def __init__(self, config, monitor, output_name):
        super().__init__(title="Crosshair")
        self.config = config
        self.monitor = monitor
        self.output_name = output_name
        self._alive = True
        self._pass_attempts = 0

        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_accept_focus(False)
        self.set_app_paintable(True)
        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None and screen.is_composited():
            self.set_visual(visual)
        self.set_name("niri-crosshair")
        self.set_size_request(WINDOW_SIZE, WINDOW_SIZE)

        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_namespace(self, "niri-crosshair")
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
        for edge in (
            GtkLayerShell.Edge.TOP,
            GtkLayerShell.Edge.BOTTOM,
            GtkLayerShell.Edge.LEFT,
            GtkLayerShell.Edge.RIGHT,
        ):
            GtkLayerShell.set_anchor(self, edge, True)
        geo = monitor.get_geometry() if monitor is not None else None
        width = geo.width if geo is not None else WINDOW_SIZE
        height = geo.height if geo is not None else WINDOW_SIZE
        margin_x = max(0, (width - WINDOW_SIZE) // 2)
        margin_y = max(0, (height - WINDOW_SIZE) // 2)
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, margin_y)
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.BOTTOM, margin_y)
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.LEFT, margin_x)
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.RIGHT, margin_x)
        GtkLayerShell.set_exclusive_zone(self, -1)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.NONE)
        if monitor is not None:
            GtkLayerShell.set_monitor(self, monitor)

        self.area = Gtk.DrawingArea()
        self.area.set_size_request(WINDOW_SIZE, WINDOW_SIZE)
        self.area.connect("draw", self._draw)
        self.add(self.area)
        self.connect("destroy", self._on_destroy)

    def _draw(self, _widget, cr):
        xhair.draw_crosshair(cr, self.config, WINDOW_SIZE / 2.0, WINDOW_SIZE / 2.0)
        return False

    def set_config(self, config):
        self.config = config
        if self.area is not None:
            self.area.queue_draw()

    def _apply_passthrough(self):
        if not self._alive:
            return False
        gdk_window = self.get_window()
        if gdk_window is None:
            self._pass_attempts += 1
            return self._pass_attempts < 20
        try:
            gdk_window.set_pass_through(True)
        except Exception as exc:
            print(f"crosshair: set_pass_through: {exc}", file=sys.stderr)
        try:
            region = cairo.Region()
            gdk_window.input_shape_combine_region(region, 0, 0)
            if self.area is not None:
                self.area.input_shape_combine_region(region)
        except Exception as exc:
            print(f"crosshair: input shape: {exc}", file=sys.stderr)
        return False

    def _on_destroy(self, *_args):
        self._alive = False


class CrosshairDaemon:
    def __init__(self):
        self.window = None
        self.current_output = None
        self.mtime = None
        self.config = xhair.load_config()
        self.reload_requested = False
        self._poll_count = 0

    def _file_mtime(self):
        try:
            return os.path.getmtime(xhair.CONFIG_PATH)
        except OSError:
            return None

    def reload(self, force=False):
        mtime = self._file_mtime()
        changed = force or self.reload_requested or mtime != self.mtime
        self.reload_requested = False
        self.mtime = mtime
        if changed:
            self.config = xhair.load_config()
        if not self.config.get("enabled", False):
            self._destroy_window()
            self.current_output = None
            return True
        output, monitor = focused_output_info()
        if self.window is None or (output and output != self.current_output):
            self._destroy_window()
            self.current_output = output
            self.window = CrosshairWindow(self.config, monitor, output)
            self.window.show_all()
            GLib.timeout_add(0, self._apply_passthrough)
        else:
            self.window.set_config(self.config)
        return True

    def _apply_passthrough(self):
        if self.window is not None:
            self.window._apply_passthrough()
        return False

    def _destroy_window(self):
        if self.window is not None:
            try:
                self.window.destroy()
            except Exception:
                pass
            self.window = None

    def _tick(self):
        self._poll_count += 1
        self.reload()
        if self._poll_count % 5 == 0 and self.config.get("enabled", False):
            output, _monitor = focused_output_info()
            if output and output != self.current_output:
                self.reload(force=True)
        return True

    def request_reload(self):
        self.reload_requested = True
        GLib.idle_add(lambda: (self.reload(), False)[1])
        return False

    def quit(self):
        self._destroy_window()
        Gtk.main_quit()
        return False


def acquire_instance():
    try:
        handle = open(xhair.LOCKFILE, "w")
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except Exception:
        return None


def main():
    lock_handle = acquire_instance()
    if lock_handle is None:
        return 0
    try:
        with open(xhair.PIDFILE, "w") as handle:
            handle.write(str(os.getpid()))
    except Exception:
        pass

    daemon = CrosshairDaemon()

    def _sigusr1(*_args):
        GLib.idle_add(daemon.request_reload)

    def _sigterm(*_args):
        GLib.idle_add(daemon.quit)

    signal.signal(signal.SIGUSR1, _sigusr1)
    signal.signal(signal.SIGTERM, _sigterm)
    signal.signal(signal.SIGINT, _sigterm)

    daemon.reload(force=True)
    GLib.timeout_add(400, daemon._tick)
    try:
        Gtk.main()
    finally:
        daemon._destroy_window()
        try:
            os.unlink(xhair.PIDFILE)
        except OSError:
            pass
        try:
            lock_handle.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
