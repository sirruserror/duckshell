#!/usr/bin/env python3
"""duckshell power menu — GTK3 + gtk-layer-shell overlay.

Replaces the wlogout grid: blurs the desktop, shows the user's avatar and
name, and lays out compact Nerd Font action buttons inline.
"""
import glob
import json
import math
import os
import signal
import subprocess
import sys

os.environ.setdefault("GDK_BACKEND", "wayland")

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("GtkLayerShell", "0.1")

from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, GtkLayerShell

HOME = os.path.expanduser("~")
sys.path.insert(0, os.path.join(HOME, ".config/niri-anim"))
from anim import fade_in, fade_out, ease_out_quint, ease_in_cubic  # noqa: E402
CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "power-menu"
)
STYLE_PATH = os.path.join(CONFIG_DIR, "style.css")
PIDFILE = os.path.join(
    os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "niri-power-menu.pid"
)


def display_name():
    name = ""
    handle = ""
    try:
        import json
        with open(os.path.join(CONFIG_DIR, "user.json")) as _fh:
            _user = json.load(_fh)
        name = (_user.get("name") or "").strip()
        handle = (_user.get("handle") or "").strip()
    except Exception:
        pass
    if not name:
        try:
            name = subprocess.check_output(
                ["git", "config", "--global", "user.name"],
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
        except Exception:
            pass
    if not name:
        try:
            import pwd

            name = pwd.getpwuid(os.getuid()).pw_gecos.split(",")[0].strip()
        except Exception:
            name = ""
    if not name:
        name = os.environ.get("USER", "User")
    if not handle:
        handle = "@" + os.environ.get("USER", "user")
    elif not handle.startswith("@"):
        handle = "@" + handle
    return name, handle


def find_avatar():
    user = os.environ.get("USER", "")
    candidates = [
        os.path.join(CONFIG_DIR, "avatar.png"),
        os.path.join(HOME, ".face"),
        os.path.join(HOME, ".face.icon"),
        f"/var/lib/AccountsService/icons/{user}" if user else "",
    ]
    candidates += sorted(
        glob.glob(
            os.path.join(HOME, ".local/share/Steam/config/avatarcache/*.png")
        )
    )
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def focused_monitor():
    """Match niri's focused output to its GDK monitor."""
    try:
        out = subprocess.check_output(
            ["niri", "msg", "-j", "focused-output"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
        logical = json.loads(out).get("logical", {})
        target = (
            logical.get("x"),
            logical.get("y"),
            logical.get("width"),
            logical.get("height"),
        )
        gdk_display = Gdk.Display.get_default()
        for i in range(gdk_display.get_n_monitors()):
            monitor = gdk_display.get_monitor(i)
            geometry = monitor.get_geometry()
            if (geometry.x, geometry.y, geometry.width, geometry.height) == target:
                return monitor
    except Exception:
        pass
    return None


class Avatar(Gtk.DrawingArea):
    """Square avatar drawn with a rounded-rectangle clip."""

    def __init__(self, path, size=168, radius=26):
        super().__init__()
        self.radius = radius
        self.pixbuf = None
        self.focus_ring = False
        if path:
            try:
                self.pixbuf = GdkPixbuf.Pixbuf.new_from_file(path)
            except Exception:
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

    def on_draw(self, widget, cr):
        width = widget.get_allocated_width()
        height = widget.get_allocated_height()
        radius = self.radius

        # dark placeholder / backing plate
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

        # hairline border
        cr.save()
        self.rounded_rect(cr, 1.25, 1.25, width - 2.5, height - 2.5, radius - 1)
        cr.set_source_rgba(1, 1, 1, 0.30)
        cr.set_line_width(2.0)
        cr.stroke()
        cr.restore()
        return False


class PowerMenu(Gtk.Window):
    def __init__(self):
        super().__init__(title="Power Menu")
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_app_paintable(True)
        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None and screen.is_composited():
            self.set_visual(visual)
        self.set_name("power-menu")

        provider = Gtk.CssProvider()
        try:
            provider.load_from_path(STYLE_PATH)
            Gtk.StyleContext.add_provider_for_screen(
                screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_USER + 1
            )
        except Exception as exc:
            print(f"power-menu: CSS: {exc}", file=sys.stderr)

        self.closing = False
        self.card = None
        self.outer = None
        self.hint_label = None
        self.actions = [
            ("lock", "", "Lock", "Lock the session", self.do_lock, "l"),
            ("logout", "", "Log Out", "Exit the session", self.do_logout, "e"),
            ("suspend", "", "Suspend", "Suspend the system", self.do_suspend, "u"),
            ("reboot", "", "Restart", "Reboot the system", self.do_reboot, "r"),
            ("shutdown", "", "Power Off", "Power off the system", self.do_shutdown, "s"),
        ]
        self.buttons = []
        self.build_ui()

        self.connect("key-press-event", self.on_key)
        self.connect("destroy", lambda _w: Gtk.main_quit())
        signal.signal(signal.SIGUSR1, self._on_sigusr1)
        signal.signal(signal.SIGTERM, self._on_sigterm)

        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_namespace(self, "power-menu")
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
        for edge in (
            GtkLayerShell.Edge.TOP,
            GtkLayerShell.Edge.BOTTOM,
            GtkLayerShell.Edge.LEFT,
            GtkLayerShell.Edge.RIGHT,
        ):
            GtkLayerShell.set_anchor(self, edge, True)
        GtkLayerShell.set_keyboard_mode(
            self, GtkLayerShell.KeyboardMode.EXCLUSIVE
        )
        GtkLayerShell.set_exclusive_zone(self, -1)
        monitor = focused_monitor()
        if monitor is not None:
            GtkLayerShell.set_monitor(self, monitor)

        self.show_all()
        self.play_intro()
        if self.buttons:
            self.buttons[0].grab_focus()

    def play_intro(self):
        if self.card is None:
            return
        fade_in(self.card, duration=380, delay=10, from_opacity=0.0, easing=ease_out_quint)
        for index, button in enumerate(self.buttons):
            fade_in(button, duration=320, delay=170 + index * 55, easing=ease_out_quint)
        if self.hint_label is not None:
            fade_in(self.hint_label, duration=360, delay=430, from_opacity=0.0, easing=ease_out_quint)

    def _on_sigusr1(self, *_args):
        GLib.idle_add(self._sig_close_request)

    def _on_sigterm(self, *_args):
        GLib.idle_add(self._sig_term_request)

    def _sig_close_request(self):
        self.animate_close()
        return False

    def _sig_term_request(self):
        Gtk.main_quit()
        return False

    def animate_close(self, action=None):
        if self.closing:
            return
        self.closing = True
        for button in self.buttons:
            button.set_sensitive(False)

        def finish():
            if action is not None:
                self.hide()
                while Gtk.events_pending():
                    Gtk.main_iteration()
                try:
                    action()
                finally:
                    self.destroy()
            else:
                self.destroy()

        if self.card is None:
            finish()
            return
        fade_out(self.card, duration=190, easing=ease_in_cubic, on_done=finish)

    def build_ui(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        outer.get_style_context().add_class("backdrop")
        outer.set_hexpand(True)
        outer.set_vexpand(True)
        self.outer = outer

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        card.get_style_context().add_class("card")
        card.set_halign(Gtk.Align.CENTER)
        card.set_valign(Gtk.Align.CENTER)
        card.set_opacity(0.0)
        self.card = card

        avatar = Avatar(find_avatar())
        avatar.set_halign(Gtk.Align.CENTER)
        avatar.set_margin_bottom(12)
        card.pack_start(avatar, False, False, 0)

        name, handle = display_name()
        name_label = Gtk.Label(label=name)
        name_label.set_name("user-name")
        name_label.set_justify(Gtk.Justification.CENTER)
        card.pack_start(name_label, False, False, 0)

        handle_label = Gtk.Label(label=handle)
        handle_label.set_name("user-handle")
        handle_label.set_justify(Gtk.Justification.CENTER)
        card.pack_start(handle_label, False, False, 0)

        divider = Gtk.Box()
        divider.set_name("divider")
        divider.set_size_request(380, 2)
        divider.set_halign(Gtk.Align.CENTER)
        divider.set_margin_top(16)
        divider.set_margin_bottom(18)
        card.pack_start(divider, False, False, 0)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        row.set_halign(Gtk.Align.CENTER)
        for index, (_ident, icon, label, tip, _cb, _key) in enumerate(self.actions):
            button = Gtk.Button()
            button.set_name(f"btn-{_ident}")
            button.get_style_context().add_class("power-button")
            button.set_relief(Gtk.ReliefStyle.NONE)
            button.set_can_focus(True)
            button.set_tooltip_text(tip)

            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            box.set_halign(Gtk.Align.CENTER)
            box.set_valign(Gtk.Align.CENTER)
            icon_label = Gtk.Label(label=icon)
            icon_label.get_style_context().add_class("power-icon")
            icon_label.set_halign(Gtk.Align.CENTER)
            text_label = Gtk.Label(label=label)
            text_label.get_style_context().add_class("power-label")
            text_label.set_halign(Gtk.Align.CENTER)
            box.pack_start(icon_label, False, False, 0)
            box.pack_start(text_label, False, False, 0)

            button.add(box)
            button.set_size_request(104, 86)
            button.set_opacity(0.0)
            button.connect("clicked", lambda _b, i=index: self.activate(i))
            button.connect("enter-notify-event", self.on_enter)
            row.pack_start(button, False, False, 0)
            self.buttons.append(button)

        card.pack_start(row, False, False, 0)

        hint = Gtk.Label(label="← →  navigate   ·   Enter  select   ·   Esc  close")
        hint.set_name("hint")
        hint.set_margin_top(14)
        hint.set_opacity(0.0)
        self.hint_label = hint
        card.pack_start(hint, False, False, 0)

        outer.pack_start(card, True, True, 0)
        self.add(outer)

    def on_enter(self, widget, _event):
        widget.grab_focus()
        return False

    def on_key(self, _widget, event):
        keyval = event.keyval
        state = event.state & Gtk.accelerator_get_default_mod_mask()

        if keyval == Gdk.KEY_Escape:
            self.animate_close()
            return True

        if keyval in (
            Gdk.KEY_Left,
            Gdk.KEY_Up,
            Gdk.KEY_ISO_Left_Tab,
            Gdk.KEY_Tab,
        ):
            backwards = keyval in (Gdk.KEY_Left, Gdk.KEY_Up, Gdk.KEY_ISO_Left_Tab)
            self.move_focus(-1 if backwards else 1)
            return True

        if keyval in (Gdk.KEY_Right, Gdk.KEY_Down):
            self.move_focus(1)
            return True

        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space):
            self.activate_focused()
            return True

        if state == 0 and 0 < keyval < 0x110000:
            char = chr(keyval).lower()
            for index, (_ident, _icon, _label, _tip, _cb, key) in enumerate(
                self.actions
            ):
                if char == key:
                    self.activate(index)
                    return True
        return False

    def move_focus(self, delta):
        focused = self.get_focus()
        index = self.buttons.index(focused) if focused in self.buttons else 0
        index = (index + delta) % len(self.buttons)
        self.buttons[index].grab_focus()

    def activate_focused(self):
        focused = self.get_focus()
        if focused in self.buttons:
            self.activate(self.buttons.index(focused))
        elif self.buttons:
            self.activate(0)

    def activate(self, index):
        callback = self.actions[index][4]
        self.animate_close(action=callback)

    @staticmethod
    def run_cmd(argv, shell=False):
        try:
            subprocess.Popen(
                argv,
                shell=shell,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except Exception as exc:
            print(f"power-menu: {exc}", file=sys.stderr)

    def do_lock(self):
        self.run_cmd(["/home/tuff/.local/bin/niri-lock"])

    def do_logout(self):
        self.run_cmd(
            'niri msg action quit 2>/dev/null || loginctl terminate-user "$USER"',
            shell=True,
        )

    def do_suspend(self):
        self.run_cmd(["systemctl", "suspend"])

    def do_reboot(self):
        self.run_cmd(["systemctl", "reboot"])

    def do_shutdown(self):
        self.run_cmd(["systemctl", "poweroff"])


def main():
    try:
        with open(PIDFILE, "w") as handle:
            handle.write(str(os.getpid()))
    except Exception:
        pass
    PowerMenu()
    try:
        Gtk.main()
    finally:
        try:
            os.unlink(PIDFILE)
        except OSError:
            pass


if __name__ == "__main__":
    main()
