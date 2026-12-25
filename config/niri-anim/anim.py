"""duckshell — shared GTK3 animation helpers.

Pure GLib/PyGObject; no external animation dependencies.
"""
import math
import time

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")

from gi.repository import Gdk, GLib, Gtk


# ── easing ────────────────────────────────────────────────────────────────────
def clamp(value, lo=0.0, hi=1.0):
    return lo if value < lo else hi if value > hi else value


def ease_out_cubic(t):
    t = clamp(t)
    return 1.0 - (1.0 - t) ** 3


def ease_in_cubic(t):
    t = clamp(t)
    return t ** 3


def ease_out_quint(t):
    t = clamp(t)
    return 1.0 - (1.0 - t) ** 5


def ease_in_out_cubic(t):
    t = clamp(t)
    if t < 0.5:
        return 4.0 * t ** 3
    return 1.0 - ((-2.0 * t + 2.0) ** 3) / 2.0


def ease_out_expo(t):
    t = clamp(t)
    return 1.0 if t >= 1.0 else 1.0 - 2.0 ** (-10.0 * t)


def ease_out_back(t, overshoot=1.15):
    t = clamp(t)
    c3 = overshoot + 1.0
    return 1.0 + c3 * (t - 1.0) ** 3 + overshoot * (t - 1.0) ** 2


# ── animation engine ──────────────────────────────────────────────────────────
class Animator:
    """Time-based tween driven by GLib at ~60 fps."""

    def __init__(self, duration_ms, on_update, on_done=None, easing=ease_out_cubic, fps=60):
        self.duration = max(1, int(duration_ms))
        self.on_update = on_update
        self.on_done = on_done
        self.easing = easing
        self.interval = max(8, int(1000 / max(1, fps)))
        self.started_at = time.monotonic()
        self.source_id = None
        self.done = False
        self._cancelled = False

    def start(self):
        self.source_id = GLib.timeout_add(self.interval, self._tick)
        return self

    def cancel(self):
        self._cancelled = True
        if self.source_id is not None:
            GLib.source_remove(self.source_id)
            self.source_id = None

    def _tick(self):
        if self._cancelled:
            return False
        elapsed = (time.monotonic() - self.started_at) * 1000.0
        raw = clamp(elapsed / self.duration)
        eased = self.easing(raw)
        try:
            self.on_update(eased, raw)
        except Exception:
            pass
        if raw >= 1.0:
            self.source_id = None
            self.done = True
            if self.on_done is not None:
                try:
                    self.on_done()
                except Exception:
                    pass
            return False
        return True


def animate(duration_ms, on_update, on_done=None, easing=ease_out_cubic, fps=60):
    return Animator(duration_ms, on_update, on_done, easing, fps).start()


def delayed(delay_ms, callback):
    def _run():
        try:
            callback()
        except Exception:
            pass
        return False

    return GLib.timeout_add(max(0, int(delay_ms)), _run)


# ── widget entrance / exit ────────────────────────────────────────────────────
def fade_in(widget, duration=280, delay=0, from_opacity=0.0, easing=ease_out_quint, on_done=None):
    widget.set_opacity(from_opacity)

    def _start():
        def _update(p, _raw):
            widget.set_opacity(from_opacity + (1.0 - from_opacity) * p)

        animate(duration, _update, on_done=on_done, easing=easing)
        return False

    if delay > 0:
        return delayed(delay, _start)
    return _start()


def fade_out(widget, duration=160, delay=0, on_done=None, easing=ease_in_cubic):
    def _run():
        start_opacity = widget.get_opacity() or 1.0

        def _update(p, _raw):
            widget.set_opacity(max(0.0, start_opacity * (1.0 - p)))

        animate(duration, _update, on_done=on_done, easing=easing)
        return False

    if delay > 0:
        return delayed(delay, _run)
    return _run()


def slide_fade_in(widget, offset=22, duration=360, delay=0, on_done=None, easing=ease_out_quint):
    """Fade in and gently settle from a vertical offset (centered cards / hero blocks)."""
    base_margin = getattr(widget, "_anim_base_margin_top", None)
    if base_margin is None:
        base_margin = widget.get_margin_top()
        widget._anim_base_margin_top = base_margin
    widget.set_opacity(0.0)
    widget.set_margin_top(base_margin + offset)

    def _start():
        def _update(p, _raw):
            widget.set_opacity(p)
            widget.set_margin_top(base_margin + offset * (1.0 - p))

        def _done():
            widget.set_opacity(1.0)
            widget.set_margin_top(base_margin)
            widget._anim_base_margin_top = None
            if on_done is not None:
                on_done()

        animate(duration, _update, on_done=_done, easing=easing)
        return False

    if delay > 0:
        return delayed(delay, _start)
    return _start()


def slide_fade_out(widget, offset=-18, duration=180, on_done=None, easing=ease_in_cubic):
    base_margin = getattr(widget, "_anim_base_margin_top", None)
    if base_margin is None:
        base_margin = widget.get_margin_top()
        widget._anim_base_margin_top = base_margin
    start_opacity = widget.get_opacity() or 1.0

    def _update(p, _raw):
        widget.set_opacity(max(0.0, start_opacity * (1.0 - p)))
        widget.set_margin_top(base_margin + offset * p)

    def _done():
        widget.set_opacity(0.0)
        widget.set_margin_top(base_margin)
        widget._anim_base_margin_top = None
        if on_done is not None:
            on_done()

    return animate(duration, _update, on_done=_done, easing=easing)


def stagger_fade_in(widgets, delay=0, step=45, duration=260):
    for index, widget in enumerate(widgets):
        fade_in(widget, duration=duration, delay=delay + index * step)


# ── smooth scrolling ──────────────────────────────────────────────────────────
def smooth_scroll_to(adjustment, target, duration=220, easing=ease_out_cubic):
    start = adjustment.get_value()
    target = clamp(target, adjustment.get_lower(), adjustment.get_upper() - adjustment.get_page_size())
    if abs(target - start) < 0.5:
        return None

    def _update(p, _raw):
        adjustment.set_value(start + (target - start) * p)

    return animate(duration, _update, easing=easing)


def scroll_to_bottom(scroller, duration=220):
    adj = scroller.get_vadjustment()
    target = max(adj.get_lower(), adj.get_upper() - adj.get_page_size())

    def _later():
        adj2 = scroller.get_vadjustment()
        smooth_scroll_to(
            adj2,
            max(adj2.get_lower(), adj2.get_upper() - adj2.get_page_size()),
            duration=duration,
        )
        return False

    GLib.timeout_add(16, _later)


# ── animated backdrop ─────────────────────────────────────────────────────────
class AuroraBackdrop(Gtk.DrawingArea):
    """Slow monochrome light-drift behind glass overlays.

    The compositor blurs the desktop behind the layer surface; this widget only
    adds a translucent dim + drifting silver glows and dust so the blur still
    shows through.
    """

    def __init__(self, dim=0.38, glow=0.075, dust=34):
        super().__init__()
        self.dim = dim
        self.glow = glow
        self.dust_count = dust
        self._running = False
        self._source = None
        self._start = time.monotonic()
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_can_focus(False)
        self.connect("draw", self._on_draw)
        self.connect("destroy", self._on_destroy)
        self._dust = []
        for i in range(dust):
            # Deterministic pseudo-random positions/speeds.
            x = (math.sin(i * 12.9898 + 1.3) * 43758.5453) % 1.0
            y = (math.sin(i * 78.233 + 4.7) * 24634.6345) % 1.0
            speed = 0.004 + ((i * 37) % 100) / 100.0 * 0.012
            phase = (i * 0.73) % 6.28
            size = 1.2 + ((i * 13) % 10) / 10.0 * 1.8
            alpha = 0.10 + ((i * 29) % 50) / 100.0 * 0.22
            self._dust.append((x, y, speed, phase, size, alpha))

    def start(self):
        # Static backdrop: a single paint is dramatically cheaper than a
        # full-screen 30 fps Cairo redraw and keeps typing/streaming fluid.
        self.queue_draw()

    def stop(self):
        pass

    def _on_destroy(self, _widget):
        pass

    def _tick(self):
        return False

    @staticmethod
    def _rounded_rect(cr, x, y, w, h, r):
        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
        cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
        cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()

    @staticmethod
    def _glow_blob(cr, cx, cy, radius, alpha):
        if alpha <= 0:
            return
        pattern = cairo.RadialGradient(cx, cy, 0, cx, cy, radius)
        pattern.add_color_stop_rgba(0.0, 1, 1, 1, alpha)
        pattern.add_color_stop_rgba(0.45, 0.82, 0.82, 0.82, alpha * 0.42)
        pattern.add_color_stop_rgba(1.0, 0.55, 0.55, 0.55, 0.0)
        cr.set_source(pattern)
        cr.paint()

    def _on_draw(self, widget, cr):
        width = widget.get_allocated_width()
        height = widget.get_allocated_height()
        if width <= 0 or height <= 0:
            return False
        t = 0.0
        # Dim layer (keeps niri's blur visible underneath).
        cr.set_source_rgba(0.015, 0.015, 0.015, self.dim)
        cr.paint()

        # Drifting silver light pools.
        blobs = [
            (
                width * (0.26 + 0.10 * math.sin(t * 0.12)),
                height * (0.22 + 0.08 * math.cos(t * 0.09)),
                min(width, height) * 0.85,
                self.glow * (0.92 + 0.08 * math.sin(t * 0.33)),
            ),
            (
                width * (0.78 + 0.09 * math.cos(t * 0.10 + 1.4)),
                height * (0.30 + 0.10 * math.sin(t * 0.08 + 0.7)),
                min(width, height) * 0.75,
                self.glow * 0.78 * (0.90 + 0.10 * math.sin(t * 0.27 + 1.0)),
            ),
            (
                width * (0.52 + 0.14 * math.sin(t * 0.07 + 2.0)),
                height * (0.88 + 0.06 * math.cos(t * 0.11 + 0.4)),
                min(width, height) * 0.95,
                self.glow * 0.65,
            ),
        ]
        for cx, cy, radius, alpha in blobs:
            self._glow_blob(cr, cx, cy, radius, alpha)

        # Dust motes (tiny rounded squares, slow upward drift).
        for x0, y0, speed, phase, size, alpha in self._dust:
            y = (y0 - t * speed * 0.35) % 1.0
            x = x0 + 0.012 * math.sin(t * 0.35 + phase)
            px = x * width
            py = y * height
            twinkle = 0.55 + 0.45 * math.sin(t * 0.9 + phase)
            cr.set_source_rgba(0.95, 0.95, 0.95, alpha * twinkle)
            self._rounded_rect(cr, px, py, size, size, size * 0.42)
            cr.fill()

        # Soft vignette for focus.
        vg = cairo.RadialGradient(
            width / 2, height / 2, min(width, height) * 0.25,
            width / 2, height / 2, max(width, height) * 0.72,
        )
        vg.add_color_stop_rgba(0.0, 0, 0, 0, 0.0)
        vg.add_color_stop_rgba(0.65, 0, 0, 0, 0.08)
        vg.add_color_stop_rgba(1.0, 0, 0, 0, 0.52)
        cr.set_source(vg)
        cr.paint()
        return False


class PulseOrb(Gtk.DrawingArea):
    """Animated rounded-square duckshell spark (used by overlays)."""

    def __init__(self, size=44, phase=0.0, animate=True):
        super().__init__()
        self.size = size
        self.phase = phase
        self.tick = 0.0
        self._source = None
        self.set_size_request(size, size)
        self.set_halign(Gtk.Align.CENTER)
        self.set_valign(Gtk.Align.CENTER)
        self.set_can_focus(False)
        self.connect("draw", self._draw)
        self.connect("destroy", self._on_destroy)
        if animate:
            self._source = GLib.timeout_add(66, self._tick)

    def _on_destroy(self, _widget):
        if self._source is not None:
            GLib.source_remove(self._source)
            self._source = None

    def _tick(self):
        if self._source is None:
            return False
        self.tick += 0.066
        self.queue_draw()
        return True

    @staticmethod
    def _round(cr, x, y, w, h, r):
        r = max(0.0, min(r, w / 2, h / 2))
        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
        cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
        cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()

    def _draw(self, widget, cr):
        w = widget.get_allocated_width()
        h = widget.get_allocated_height()
        if w <= 0 or h <= 0:
            return False
        r = max(6.0, w * 0.28)
        pulse = 0.5 + 0.5 * math.sin(self.tick * 2.2 + self.phase)

        glow = cairo.RadialGradient(w / 2, h / 2, 0, w / 2, h / 2, w * 0.9)
        glow.add_color_stop_rgba(0.0, 1, 1, 1, 0.09 + 0.08 * pulse)
        glow.add_color_stop_rgba(1.0, 1, 1, 1, 0.0)
        cr.set_source(glow)
        self._round(cr, 0, 0, w, h, r)
        cr.fill()

        cr.save()
        self._round(cr, 1, 1, w - 2, h - 2, r)
        cr.set_source_rgba(0.105, 0.105, 0.115, 0.96)
        cr.fill_preserve()
        cr.set_source_rgba(1, 1, 1, 0.26 + 0.14 * pulse)
        cr.set_line_width(max(1.2, w * 0.045))
        cr.stroke()
        cr.restore()

        cx, cy = w / 2, h / 2
        s = w * 0.22 * (0.92 + 0.08 * pulse)
        cr.save()
        cr.translate(cx, cy)
        cr.rotate(self.tick * 0.35)
        cr.set_source_rgba(1, 1, 1, 0.80 + 0.20 * pulse)
        for i in range(4):
            long = s if i % 2 == 0 else s * 0.30
            cr.move_to(0, -long)
            cr.line_to(long, 0)
            cr.line_to(0, long)
            cr.line_to(-long, 0)
            cr.close_path()
            cr.fill()
            cr.rotate(math.pi / 2)
        cr.restore()
        return False
