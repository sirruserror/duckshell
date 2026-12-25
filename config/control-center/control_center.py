#!/usr/bin/env python3
"""duckshell Control Centre — animated GTK3 + gtk-layer-shell panel.

Slides in from the right below Waybar, with staggered cards, DND sync with
SwayNC, quick toggles, PipeWire volume, calendar and notification cleanup.
"""
import calendar
import datetime
import os
import signal
import subprocess
import sys
import threading

os.environ.setdefault("GDK_BACKEND", "wayland")

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GtkLayerShell", "0.1")

from gi.repository import Gdk, GLib, Gtk, GtkLayerShell

HOME = os.path.expanduser("~")
CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "control-center"
)
STYLE_PATH = os.path.join(CONFIG_DIR, "style.css")
PIDFILE = os.path.join(
    os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "niri-control-center.pid"
)
sys.path.insert(0, os.path.join(HOME, ".config/niri-anim"))
from anim import delayed, fade_in, ease_out_quint  # noqa: E402

PANEL_WIDTH = 430
PANEL_HEIGHT = 840
TOP_MARGIN = 66
RIGHT_MARGIN = 14


def run(args, timeout=4):
    try:
        return subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except Exception as exc:
        return subprocess.CompletedProcess(args, 1, "", str(exc))


def focused_monitor():
    """Match niri's focused output to its GDK monitor by logical geometry."""
    try:
        proc = run(["niri", "msg", "-j", "focused-output"], timeout=3)
        logical = __import__("json").loads(proc.stdout).get("logical", {})
        target = (
            logical.get("x"),
            logical.get("y"),
            logical.get("width"),
            logical.get("height"),
        )
        display = Gdk.Display.get_default()
        for index in range(display.get_n_monitors()):
            monitor = display.get_monitor(index)
            geo = monitor.get_geometry()
            if (geo.x, geo.y, geo.width, geo.height) == target:
                return monitor
    except Exception:
        pass
    display = Gdk.Display.get_default()
    return display.get_primary_monitor() or display.get_monitor(0)


class ControlCentre(Gtk.Window):
    def __init__(self):
        super().__init__(title="Control Centre")
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_app_paintable(True)
        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None and screen.is_composited():
            self.set_visual(visual)
        self.set_name("niri-control-center")
        self.set_size_request(PANEL_WIDTH, PANEL_HEIGHT)

        provider = Gtk.CssProvider()
        try:
            provider.load_from_path(STYLE_PATH)
            Gtk.StyleContext.add_provider_for_screen(
                screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_USER + 2
            )
        except Exception as exc:
            print(f"control-center: CSS: {exc}", file=sys.stderr)

        self.closing = False
        self._volume_guard = True
        self._volume_timer = None
        self._dnd_guard = True
        self._wired = set()
        self._cards = []

        self.connect("key-press-event", self.on_key)
        self.connect("destroy", lambda _w: Gtk.main_quit())
        signal.signal(signal.SIGUSR1, self._on_sigusr1)
        signal.signal(signal.SIGTERM, self._on_sigterm)

        self.build_ui()
        self.attach_feedback()

        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_namespace(self, "niri-control-center")
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.TOP, True)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.RIGHT, True)
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, TOP_MARGIN)
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.RIGHT, RIGHT_MARGIN)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.EXCLUSIVE)
        GtkLayerShell.set_exclusive_zone(self, -1)
        monitor = focused_monitor()
        if monitor is not None:
            GtkLayerShell.set_monitor(self, monitor)

        self.show_all()
        self.refresh_state()
        self.play_intro()

    def play_intro(self):
        self.revealer.set_reveal_child(False)
        delayed(24, lambda: self.revealer.set_reveal_child(True) or False)
        self.header.set_opacity(0.0)
        fade_in(self.header, duration=300, delay=70, easing=ease_out_quint)
        for index, card in enumerate(self._cards):
            card.set_opacity(0.0)
            fade_in(card, duration=340, delay=110 + index * 55, easing=ease_out_quint)
        self.footer.set_opacity(0.0)
        fade_in(self.footer, duration=320, delay=420, easing=ease_out_quint)

    def animate_close(self, action=None):
        if self.closing:
            return
        self.closing = True
        for card in self._cards:
            card.set_sensitive(False)
        self.revealer.set_reveal_child(False)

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
            return False

        delayed(290, finish)

    def _on_sigusr1(self, *_args):
        GLib.idle_add(self._sig_close)
        return False

    def _on_sigterm(self, *_args):
        GLib.idle_add(self._sig_term)
        return False

    def _sig_close(self):
        self.animate_close()
        return False

    def _sig_term(self):
        Gtk.main_quit()
        return False

    def on_key(self, _widget, event):
        if self.closing:
            return True
        if event.keyval == Gdk.KEY_Escape:
            self.animate_close()
            return True
        return False

    def pulse(self, widget, low=0.68, duration=170):
        try:
            if widget.get_visible():
                widget.set_opacity(low)
                fade_in(widget, duration=duration, from_opacity=low, easing=ease_out_quint)
        except Exception:
            pass

    def pulse_label(self, label, text=None, low=0.35, duration=220):
        if text is not None:
            label.set_text(text)
        label.set_opacity(low)
        fade_in(label, duration=duration, from_opacity=low, easing=ease_out_quint)

    def wire(self, widget, kind="click"):
        if widget in self._wired:
            return
        if kind == "click" and isinstance(widget, Gtk.Button):
            self._wired.add(widget)
            widget.connect("clicked", lambda _b, w=widget: self.pulse(w))
        elif kind == "switch" and isinstance(widget, Gtk.Switch):
            self._wired.add(widget)
            widget.connect("notify::active", lambda w, _p: self.pulse(w, 0.78, 160))

    def attach_feedback(self):
        def visit(widget):
            if isinstance(widget, Gtk.Button):
                self.wire(widget, "click")
            elif isinstance(widget, Gtk.Switch):
                self.wire(widget, "switch")
            if isinstance(widget, Gtk.Container):
                for child in widget.get_children():
                    visit(child)

        visit(self)

    # ── layout ─────────────────────────────────────────────────────────────
    def build_ui(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        outer.get_style_context().add_class("cc-window")

        self.revealer = Gtk.Revealer()
        self.revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_LEFT)
        self.revealer.set_transition_duration(280)
        self.revealer.set_reveal_child(False)
        self.revealer.set_hexpand(True)
        self.revealer.set_vexpand(True)

        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        panel.get_style_context().add_class("cc-panel")
        panel.set_size_request(PANEL_WIDTH, PANEL_HEIGHT)
        self.revealer.add(panel)
        outer.pack_start(self.revealer, True, True, 0)
        self.add(outer)

        # header
        self.header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.header.get_style_context().add_class("cc-header")
        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        title_box.set_hexpand(True)
        title = Gtk.Label(label="Control Centre")
        title.get_style_context().add_class("cc-title")
        title.set_halign(Gtk.Align.START)
        sub = Gtk.Label(label="duckshell · monochrome")
        sub.get_style_context().add_class("cc-subtitle")
        sub.set_halign(Gtk.Align.START)
        title_box.pack_start(title, False, False, 0)
        title_box.pack_start(sub, False, False, 0)
        self.header.pack_start(title_box, True, True, 0)
        close = Gtk.Button(label="✕")
        close.get_style_context().add_class("cc-close")
        close.set_relief(Gtk.ReliefStyle.NONE)
        close.set_valign(Gtk.Align.CENTER)
        close.connect("clicked", lambda _b: self.animate_close())
        self.header.pack_end(close, False, False, 0)
        panel.pack_start(self.header, False, False, 0)

        # scroll container for the cards
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_hexpand(True)
        scroll.set_vexpand(True)
        cards = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        cards.get_style_context().add_class("cc-cards")
        scroll.add(cards)
        panel.pack_start(scroll, True, True, 0)

        # DND card
        dnd_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        dnd_card.get_style_context().add_class("cc-card")
        icon = Gtk.Label(label="")
        icon.get_style_context().add_class("cc-card-icon")
        dnd_card.pack_start(icon, False, False, 0)
        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        text_box.set_hexpand(True)
        dnd_title = Gtk.Label(label="Do Not Disturb")
        dnd_title.get_style_context().add_class("cc-card-title")
        dnd_title.set_halign(Gtk.Align.START)
        self.dnd_sub = Gtk.Label(label="Alerts on")
        self.dnd_sub.get_style_context().add_class("cc-card-sub")
        self.dnd_sub.set_halign(Gtk.Align.START)
        text_box.pack_start(dnd_title, False, False, 0)
        text_box.pack_start(self.dnd_sub, False, False, 0)
        dnd_card.pack_start(text_box, True, True, 0)
        self.dnd_switch = Gtk.Switch()
        self.dnd_switch.set_valign(Gtk.Align.CENTER)
        self.dnd_switch.connect("state-set", self.on_dnd_state_set)
        dnd_card.pack_end(self.dnd_switch, False, False, 0)
        cards.pack_start(dnd_card, False, False, 0)
        self._cards.append(dnd_card)

        # quick actions
        grid = Gtk.Grid()
        grid.set_column_homogeneous(True)
        grid.set_column_spacing(8)
        grid.get_style_context().add_class("cc-quick-grid")
        self.wifi_button = self.quick_button("󰤨", "Wi-Fi", self.on_wifi_clicked)
        self.bt_button = self.quick_button("󰂯", "Bluetooth", self.on_bt_clicked)
        self.lock_button = self.quick_button("󰌾", "Lock", self.on_lock_clicked)
        self.power_button = self.quick_button("󰐥", "Power", self.on_power_clicked)
        for index, button in enumerate((self.wifi_button, self.bt_button, self.lock_button, self.power_button)):
            grid.attach(button, index, 0, 1, 1)
        cards.pack_start(grid, False, False, 0)
        self._cards.append(grid)

        # volume card
        vol_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        vol_card.get_style_context().add_class("cc-card")
        vol_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.mute_button = Gtk.Button(label="󰕾")
        self.mute_button.get_style_context().add_class("cc-icon-button")
        self.mute_button.set_relief(Gtk.ReliefStyle.NONE)
        self.mute_button.connect("clicked", self.on_mute_clicked)
        vol_head.pack_start(self.mute_button, False, False, 0)
        vol_title = Gtk.Label(label="Volume")
        vol_title.get_style_context().add_class("cc-card-title")
        vol_title.set_halign(Gtk.Align.START)
        vol_head.pack_start(vol_title, False, False, 0)
        self.volume_label = Gtk.Label(label="—")
        self.volume_label.get_style_context().add_class("cc-value")
        self.volume_label.set_halign(Gtk.Align.END)
        vol_head.pack_end(self.volume_label, False, False, 0)
        vol_card.pack_start(vol_head, False, False, 0)
        self.volume_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.volume_scale.set_draw_value(False)
        self.volume_scale.connect("value-changed", self.on_volume_changed)
        vol_card.pack_start(self.volume_scale, False, False, 0)
        cards.pack_start(vol_card, False, False, 0)
        self._cards.append(vol_card)

        # calendar card
        cal_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        cal_card.get_style_context().add_class("cc-card")
        cal_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.cal_month_label = Gtk.Label(label="")
        self.cal_month_label.get_style_context().add_class("cc-card-title")
        self.cal_month_label.set_halign(Gtk.Align.START)
        self.cal_month_label.set_hexpand(True)
        cal_head.pack_start(self.cal_month_label, True, True, 0)
        arrows = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        prev_btn = Gtk.Button(label="‹")
        prev_btn.get_style_context().add_class("cc-icon-button")
        prev_btn.set_relief(Gtk.ReliefStyle.NONE)
        prev_btn.connect("clicked", lambda _b: self.shift_month(-1))
        arrows.pack_start(prev_btn, False, False, 0)
        next_btn = Gtk.Button(label="›")
        next_btn.get_style_context().add_class("cc-icon-button")
        next_btn.set_relief(Gtk.ReliefStyle.NONE)
        next_btn.connect("clicked", lambda _b: self.shift_month(1))
        arrows.pack_start(next_btn, False, False, 0)
        cal_head.pack_end(arrows, False, False, 0)
        cal_card.pack_start(cal_head, False, False, 0)
        self.cal_today = Gtk.Label(label="")
        self.cal_today.get_style_context().add_class("cc-card-sub")
        self.cal_today.set_halign(Gtk.Align.START)
        cal_card.pack_start(self.cal_today, False, False, 0)
        self.cal_grid = Gtk.Grid()
        self.cal_grid.set_column_homogeneous(True)
        self.cal_grid.set_row_spacing(2)
        self.cal_grid.set_column_spacing(2)
        cal_card.pack_start(self.cal_grid, False, False, 0)
        cards.pack_start(cal_card, False, False, 0)
        self._cards.append(cal_card)
        self.cal_year = datetime.date.today().year
        self.cal_month = datetime.date.today().month
        self.render_calendar(animate=False)

        # notifications card
        note_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        note_card.get_style_context().add_class("cc-card")
        note_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        note_icon = Gtk.Label(label="󰎟")
        note_icon.get_style_context().add_class("cc-card-icon")
        note_head.pack_start(note_icon, False, False, 0)
        note_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        note_text.set_hexpand(True)
        self.note_title = Gtk.Label(label="Notifications")
        self.note_title.get_style_context().add_class("cc-card-title")
        self.note_title.set_halign(Gtk.Align.START)
        self.note_summary = Gtk.Label(label="Checking…")
        self.note_summary.get_style_context().add_class("cc-card-sub")
        self.note_summary.set_halign(Gtk.Align.START)
        note_text.pack_start(self.note_title, False, False, 0)
        note_text.pack_start(self.note_summary, False, False, 0)
        note_head.pack_start(note_text, True, True, 0)
        self.clear_button = Gtk.Button(label="Clear")
        self.clear_button.get_style_context().add_class("cc-secondary")
        self.clear_button.set_relief(Gtk.ReliefStyle.NONE)
        self.clear_button.connect("clicked", self.on_clear_notifications)
        note_head.pack_end(self.clear_button, False, False, 0)
        note_card.pack_start(note_head, False, False, 0)
        cards.pack_start(note_card, False, False, 0)
        self._cards.append(note_card)

        # footer
        self.footer = Gtk.Label(label="Esc  close   ·   Mod+N  toggle")
        self.footer.get_style_context().add_class("cc-footer")
        self.footer.set_halign(Gtk.Align.CENTER)
        panel.pack_start(self.footer, False, False, 6)

    def quick_button(self, icon, label, callback):
        button = Gtk.Button()
        button.get_style_context().add_class("cc-quick-button")
        button.set_relief(Gtk.ReliefStyle.NONE)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        icon_label = Gtk.Label(label=icon)
        icon_label.get_style_context().add_class("cc-quick-icon")
        text_label = Gtk.Label(label=label)
        text_label.get_style_context().add_class("cc-quick-label")
        box.pack_start(icon_label, False, False, 0)
        box.pack_start(text_label, False, False, 0)
        button.add(box)
        button.connect("clicked", callback)
        button.icon_label = icon_label
        button.text_label = text_label
        return button

    # ── state loaders ──────────────────────────────────────────────────────
    def refresh_state(self):
        # DND
        proc = run(["swaync-client", "-D"], timeout=3)
        dnd = (proc.stdout or "").strip().lower() == "true" if proc.returncode == 0 else False
        self._dnd_guard = True
        self.dnd_switch.set_active(dnd)
        self._dnd_guard = False
        self.dnd_sub.set_text("Muted — banners suppressed" if dnd else "Alerts on")

        # Wi-Fi / Bluetooth
        threading.Thread(target=self._probe_wifi, daemon=True).start()
        threading.Thread(target=self._probe_bluetooth, daemon=True).start()

        # Volume
        self.load_volume()

        # Notifications
        self.update_notification_count()

    def _probe_wifi(self):
        proc = run(["nmcli", "radio", "wifi"], timeout=4)
        out = (proc.stdout or "").strip().lower()
        enabled = proc.returncode == 0 and out.startswith("enabled")
        available = proc.returncode == 0
        GLib.idle_add(self._apply_wifi_state, enabled, available)

    def _apply_wifi_state(self, enabled, available=True):
        ctx = self.wifi_button.get_style_context()
        if enabled:
            ctx.add_class("active")
        else:
            ctx.remove_class("active")
        self.wifi_button.set_sensitive(available)
        self.wifi_button.text_label.set_text("Wi-Fi on" if enabled else ("Wi-Fi off" if available else "Wi-Fi n/a"))
        return False

    def _probe_bluetooth(self):
        proc = run(["bluetoothctl", "show"], timeout=4)
        out = proc.stdout or ""
        enabled = proc.returncode == 0 and "Powered: yes" in out
        available = proc.returncode == 0
        GLib.idle_add(self._apply_bt_state, enabled, available)

    def _apply_bt_state(self, enabled, available=True):
        ctx = self.bt_button.get_style_context()
        if enabled:
            ctx.add_class("active")
        else:
            ctx.remove_class("active")
        self.bt_button.set_sensitive(available)
        self.bt_button.text_label.set_text(
            "Bluetooth on" if enabled else ("Bluetooth off" if available else "Bluetooth n/a")
        )
        return False

    def load_volume(self):
        proc = run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], timeout=2)
        if proc.returncode != 0:
            self.volume_scale.set_sensitive(False)
            self.mute_button.set_sensitive(False)
            self.volume_label.set_text("unavailable")
            self._volume_guard = False
            return
        out = proc.stdout or ""
        muted = "[MUTED]" in out
        percent = 0
        for token in out.split():
            try:
                percent = round(float(token.replace("Volume:", "")) * 100)
            except ValueError:
                continue
        self._volume_guard = True
        self.volume_scale.set_value(max(0, min(100, percent)))
        self._volume_guard = False
        self._volume_muted = muted
        self.volume_label.set_text(f"{percent}%" + (" · muted" if muted else ""))
        self.mute_button.set_label("󰖁" if muted else "󰕾")
        self.volume_scale.set_sensitive(True)
        self.mute_button.set_sensitive(True)

    # ── actions ────────────────────────────────────────────────────────────
    def on_dnd_state_set(self, _switch, state):
        if self._dnd_guard:
            return False
        proc = run(["swaync-client", "-dn" if state else "-df"], timeout=4)
        if proc.returncode == 0:
            self.pulse_label(
                self.dnd_sub,
                "Muted — banners suppressed" if state else "Alerts on",
            )
        else:
            self.pulse_label(self.dnd_sub, "Could not change Do Not Disturb")
        return False

    def on_wifi_clicked(self, button):
        button.set_sensitive(False)
        action = "off" if button.get_style_context().has_class("active") else "on"

        def worker():
            proc = run(["nmcli", "radio", "wifi", action], timeout=8)
            ok = proc.returncode == 0
            GLib.idle_add(self._wifi_done, ok, action)

        threading.Thread(target=worker, daemon=True).start()

    def _wifi_done(self, ok, action):
        if not ok:
            self.pulse_label(self.wifi_button.text_label, "Wi-Fi failed")
            self.wifi_button.set_sensitive(True)
            return False
        self._probe_wifi()
        return False

    def on_bt_clicked(self, button):
        button.set_sensitive(False)
        action = "off" if button.get_style_context().has_class("active") else "on"

        def worker():
            proc = run(["bluetoothctl", "power", action], timeout=8)
            GLib.idle_add(self._bt_done, proc.returncode == 0, action)

        threading.Thread(target=worker, daemon=True).start()

    def _bt_done(self, ok, action):
        if not ok:
            self.pulse_label(self.bt_button.text_label, "Bluetooth failed")
            self.bt_button.set_sensitive(True)
            return False
        self._probe_bluetooth()
        return False

    def on_lock_clicked(self, _button):
        self.animate_close(
            lambda: subprocess.Popen(
                [os.path.join(HOME, ".local/bin/niri-lock")],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        )

    def on_power_clicked(self, _button):
        self.animate_close(
            lambda: subprocess.Popen(
                [os.path.join(HOME, ".local/bin/niri-power-menu")],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        )

    def on_mute_clicked(self, button):
        def worker():
            run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"], timeout=3)
            GLib.idle_add(self._after_mute)

        threading.Thread(target=worker, daemon=True).start()

    def _after_mute(self):
        self.load_volume()
        self.pulse_label(self.volume_label)
        return False

    def on_volume_changed(self, scale):
        percent = int(round(scale.get_value()))
        if self._volume_guard:
            return
        self.pulse_label(self.volume_label, f"{percent}%")
        if self._volume_timer is not None:
            GLib.source_remove(self._volume_timer)
        self._volume_timer = GLib.timeout_add(
            70, lambda: self._apply_volume(percent) or False
        )

    def _apply_volume(self, percent):
        self._volume_timer = None
        run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{percent}%"], timeout=3)
        return False

    def render_calendar(self, animate=True):
        today = datetime.date.today()
        self.cal_month_label.set_text(
            f"{calendar.month_name[self.cal_month]} {self.cal_year}"
        )
        self.cal_today.set_text(
            f"Today · {today.strftime('%A, %d %B %Y')}"
        )
        for child in self.cal_grid.get_children():
            self.cal_grid.remove(child)
        firstweekday = 6  # Sunday
        cal = calendar.Calendar(firstweekday=firstweekday)
        weekdays = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
        for col, name in enumerate(weekdays):
            label = Gtk.Label(label=name)
            label.get_style_context().add_class("cc-cal-head")
            self.cal_grid.attach(label, col, 0, 1, 1)
        weeks = cal.monthdayscalendar(self.cal_year, self.cal_month)
        for row, week in enumerate(weeks, start=1):
            for col, day in enumerate(week):
                text = str(day) if day else ""
                label = Gtk.Label(label=text)
                label.get_style_context().add_class("cc-cal-day")
                if not day:
                    label.set_opacity(0.25)
                elif (
                    today.year == self.cal_year
                    and today.month == self.cal_month
                    and today.day == day
                ):
                    label.get_style_context().add_class("today")
                self.cal_grid.attach(label, col, row, 1, 1)
        self.cal_grid.show_all()
        if animate:
            self.cal_grid.set_opacity(0.15)
            fade_in(self.cal_grid, duration=240, from_opacity=0.15, easing=ease_out_quint)
            self.pulse_label(self.cal_month_label)

    def shift_month(self, delta):
        month = self.cal_month + delta
        year = self.cal_year
        if month < 1:
            month += 12
            year -= 1
        elif month > 12:
            month -= 12
            year += 1
        self.cal_month = month
        self.cal_year = year
        self.render_calendar(animate=True)

    def update_notification_count(self):
        proc = run(["swaync-client", "-c"], timeout=3)
        try:
            count = int((proc.stdout or "0").strip())
        except ValueError:
            count = 0
        if count == 0:
            self.pulse_label(self.note_summary, "You're all caught up")
            self.clear_button.set_sensitive(False)
        else:
            self.pulse_label(
                self.note_summary,
                f"{count} notification{'s' if count != 1 else ''} waiting",
            )
            self.clear_button.set_sensitive(True)

    def on_clear_notifications(self, _button):
        self.clear_button.set_sensitive(False)
        run(["swaync-client", "-C"], timeout=4)
        self.update_notification_count()
        self.pulse_label(self.note_title, "Cleared")


def main():
    try:
        with open(PIDFILE, "w") as handle:
            handle.write(str(os.getpid()))
    except Exception:
        pass
    ControlCentre()
    try:
        Gtk.main()
    finally:
        try:
            os.unlink(PIDFILE)
        except OSError:
            pass


if __name__ == "__main__":
    main()
