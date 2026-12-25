#!/usr/bin/env python3
"""duckshell — local AI overlay (v2).

Triggered by Mod+Shift+X. Full-screen animated layer-shell assistant:
  • drifting monochrome aurora backdrop + glass card
  • animated wordmark, shimmer progress, thinking dots, streaming caret
  • message cards, collapsible tool cards, suggestion chips
  • Whisper voice input with animated waveform
  • Ollama + full shell tool loop (run_command)
"""
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

os.environ.setdefault("GDK_BACKEND", "wayland")

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
gi.require_version("Pango", "1.0")

from gi.repository import Gdk, GLib, Gtk, GtkLayerShell, Pango

HOME = os.path.expanduser("~")
sys.path.insert(0, os.path.join(HOME, ".config/niri-anim"))
from collections import deque  # noqa: E402
from anim import (  # noqa: E402
    AuroraBackdrop,
    fade_in,
    fade_out,
    ease_in_cubic,
    ease_out_quint,
    scroll_to_bottom,
    slide_fade_in,
    slide_fade_out,
    PulseOrb,
)

CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "niri-ai"
)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
STYLE_PATH = os.path.join(CONFIG_DIR, "style.css")
PIDFILE = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "niri-ai.pid")
REC_FILE = os.path.join(
    os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "niri-ai-recording.wav"
)

DEFAULTS = {
    "endpoint": "http://127.0.0.1:11434",
    "model": "bonsai-2:27b",
    "whisper_model": os.path.join(HOME, ".local/share/whisper/ggml-base.en.bin"),
    "temperature": 0.2,
    "max_tool_rounds": 6,
    "voice_auto_send": True,
}

SYSTEM_PROMPT = """You are duckshell, a local AI assistant running on the user's Arch Linux desktop as user tuff with full shell access through the run_command tool.
- Use run_command whenever you need to inspect or change the system, files, applications, or configuration.
- Commands run with `bash -lc` as the user (no sandbox). You can chain commands and call the tool multiple times.
- Prefer safe, reversible actions. Never run destructive commands unless the user explicitly asks for them.
- Verify command results and then give a concise final answer.
- Do not narrate your plan or echo the user request; when a tool is needed, call it immediately with no preamble.
- Keep your reasoning brief."""

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Execute a shell command on the local Linux system as the user with bash -lc and return combined stdout/stderr.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Bash command line to execute"},
                    "timeout": {"type": "integer", "description": "Timeout in seconds (default 30, max 120)"},
                },
                "required": ["command"],
            },
        },
    }
]

SUGGESTIONS = [
    ("", "System pulse", "Show a concise system overview: OS, kernel, CPU, RAM, disk, GPU and uptime."),
    ("", "Disk usage", "Show disk usage and the largest directories in my home."),
    ("", "Top processes", "Show the top CPU and memory processes right now."),
    ("", "Network", "Check network connectivity, IP addresses and default route."),
    ("", "Boot errors", "Check recent system journal errors from the current boot."),
]


class CancelledError(Exception):
    pass


def load_config():
    config = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH) as handle:
            data = json.load(handle)
        if isinstance(data, dict):
            config.update(data)
    except Exception:
        pass
    return config


def focused_monitor():
    try:
        out = subprocess.check_output(
            ["niri", "msg", "-j", "focused-output"], text=True, stderr=subprocess.DEVNULL
        )
        logical = json.loads(out).get("logical", {})
        target = (logical.get("x"), logical.get("y"), logical.get("width"), logical.get("height"))
        gdk_display = Gdk.Display.get_default()
        for i in range(gdk_display.get_n_monitors()):
            geometry = gdk_display.get_monitor(i).get_geometry()
            if (geometry.x, geometry.y, geometry.width, geometry.height) == target:
                return gdk_display.get_monitor(i)
    except Exception:
        pass
    return None


def call_ollama(config, messages, on_content=None, on_thinking=None, should_cancel=None):
    payload = {
        "model": config["model"],
        "messages": messages,
        "stream": True,
        "tools": TOOLS,
        "keep_alive": "10m",
        "options": {
            "temperature": float(config.get("temperature", 0.2)),
            "num_ctx": 4096,
            "num_predict": 1024,
        },
    }
    # Qwen3 spends its whole token budget on hidden reasoning unless told not to.
    if "qwen3" in str(config.get("model", "")).lower():
        payload["think"] = False
    request = urllib.request.Request(
        config["endpoint"].rstrip("/") + "/api/chat",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    content, thinking, tool_calls = [], [], []
    if should_cancel and should_cancel():
        raise CancelledError()
    try:
        with urllib.request.urlopen(request, timeout=900) as response:
            for raw_line in response:
                if should_cancel and should_cancel():
                    raise CancelledError()
                line = raw_line.decode(errors="replace").strip()
                if not line:
                    continue
                try:
                    chunk = json.loads(line)
                except Exception:
                    continue
                if "error" in chunk:
                    raise RuntimeError(chunk["error"])
                message = chunk.get("message", {})
                if message.get("thinking"):
                    thinking.append(message["thinking"])
                    if on_thinking:
                        on_thinking(message["thinking"])
                if message.get("content"):
                    content.append(message["content"])
                    if on_content:
                        on_content(message["content"])
                if message.get("tool_calls"):
                    tool_calls.extend(message["tool_calls"])
                if chunk.get("done"):
                    break
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:500]
        raise RuntimeError(f"Ollama HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"Cannot reach Ollama at {config['endpoint']} — is the service running? ({exc.reason})"
        ) from exc
    assistant = {"role": "assistant", "content": "".join(content)}
    if tool_calls:
        assistant["tool_calls"] = tool_calls
    return assistant


def execute_tool(name, arguments):
    if name != "run_command":
        return f"Unknown tool: {name}"
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except Exception:
            arguments = {"command": arguments}
    if not isinstance(arguments, dict):
        return "Invalid tool arguments"
    command = arguments.get("command", "")
    if not command:
        return "No command provided"
    try:
        timeout = int(arguments.get("timeout", 30) or 30)
    except Exception:
        timeout = 30
    timeout = max(1, min(timeout, 120))
    try:
        proc = subprocess.run(
            ["bash", "-lc", command],
            cwd=HOME,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
        )
        output = (proc.stdout or "").strip()
        if proc.returncode != 0:
            output += f"\n[exit code {proc.returncode}]"
        if len(output) > 20000:
            output = output[:10000] + "\n… [truncated] …\n" + output[-8000:]
        return output or "(no output)"
    except subprocess.TimeoutExpired:
        return f"Command timed out after {timeout}s"
    except Exception as exc:
        return f"Command failed: {exc}"


# ── custom-drawn animated bits ────────────────────────────────────────────────
def _round_rect(cr, x, y, w, h, r):
    r = max(0.0, min(r, w / 2, h / 2))
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


class ThinkingDots(Gtk.DrawingArea):
    def __init__(self):
        super().__init__()
        self.tick = 0.0
        self.set_size_request(30, 16)
        self.set_valign(Gtk.Align.CENTER)
        self.connect("draw", self._draw)

    def set_tick(self, value):
        self.tick = value
        if self.get_visible():
            self.queue_draw()

    def _draw(self, widget, cr):
        w = widget.get_allocated_width()
        h = widget.get_allocated_height()
        bar_w, gap = 4.0, 4.0
        start_x = (w - (bar_w * 3 + gap * 2)) / 2
        for i in range(3):
            level = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(self.tick * 5.0 - i * 0.9))
            bh = 4.0 + (h - 4.0) * level
            cr.set_source_rgba(1, 1, 1, 0.32 + 0.58 * level)
            _round_rect(cr, start_x + i * (bar_w + gap), (h - bh) / 2, bar_w, bh, 2.0)
            cr.fill()
        return False


class ShimmerBar(Gtk.DrawingArea):
    def __init__(self):
        super().__init__()
        self.active = False
        self.tick = 0.0
        self.set_size_request(-1, 4)
        self.set_hexpand(True)
        self.connect("draw", self._draw)

    def set_active(self, active):
        self.active = bool(active)
        self.queue_draw()

    def set_tick(self, value):
        self.tick = value
        if self.active:
            self.queue_draw()

    def _draw(self, widget, cr):
        w, h = widget.get_allocated_width(), widget.get_allocated_height()
        if w <= 0 or h <= 0:
            return False
        cr.set_source_rgba(1, 1, 1, 0.07)
        _round_rect(cr, 0, 0, w, h, h / 2)
        cr.fill()
        if not self.active:
            return False
        seg_w = max(90.0, w * 0.26)
        pos = ((self.tick * 0.55) % 1.0) * (w + seg_w) - seg_w
        draw_x, draw_w = max(0.0, pos), min(seg_w, w) - max(0.0, -pos)
        if draw_w > 1:
            grad = cairo.LinearGradient(draw_x, 0, draw_x + draw_w, 0)
            grad.add_color_stop_rgba(0.0, 1, 1, 1, 0.0)
            grad.add_color_stop_rgba(0.5, 1, 1, 1, 0.62)
            grad.add_color_stop_rgba(1.0, 1, 1, 1, 0.0)
            cr.set_source(grad)
            _round_rect(cr, draw_x, 0, draw_w, h, h / 2)
            cr.fill()
        return False


class WaveBars(Gtk.DrawingArea):
    def __init__(self):
        super().__init__()
        self.active = False
        self.tick = 0.0
        self.set_size_request(24, 22)
        self.set_valign(Gtk.Align.CENTER)
        self.connect("draw", self._draw)

    def set_active(self, active):
        self.active = bool(active)
        self.queue_draw()

    def set_tick(self, value):
        self.tick = value
        if self.active:
            self.queue_draw()

    def _draw(self, widget, cr):
        w, h = widget.get_allocated_width(), widget.get_allocated_height()
        bars, bw, gap = 5, 3.0, 2.0
        sx = (w - (bars * bw + (bars - 1) * gap)) / 2
        for i in range(bars):
            if self.active:
                phase = self.tick * 6.0 + i * 0.9
                level = 0.25 + 0.75 * abs(math.sin(phase) * math.cos(phase * 0.6 + i))
                level *= 0.65 + 0.35 * math.sin(self.tick * 1.8 + i * 0.4) ** 2
            else:
                level = 0.35
            bh = 4.0 + (h - 4.0) * level
            cr.set_source_rgba(0.11, 0.11, 0.11, 0.95) if self.active else cr.set_source_rgba(1, 1, 1, 0.55)
            _round_rect(cr, sx + i * (bw + gap), (h - bh) / 2, bw, bh, 1.5)
            cr.fill()
        return False


# ── overlay ───────────────────────────────────────────────────────────────────
class AssistantApp(Gtk.Window):
    def __init__(self):
        super().__init__(title="duckshell AI")
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_app_paintable(True)
        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None and screen.is_composited():
            self.set_visual(visual)
        self.set_name("niri-ai")
        self.config = load_config()

        provider = Gtk.CssProvider()
        try:
            provider.load_from_path(STYLE_PATH)
            Gtk.StyleContext.add_provider_for_screen(
                screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_USER + 1
            )
        except Exception as exc:
            print(f"niri-ai: CSS: {exc}", file=sys.stderr)

        self.busy = False
        self.closing = False
        self.recording = False
        self.record_proc = None
        self.cancel_requested = False
        self.assistant_active = False
        self.active_assistant_label = None
        self.active_assistant_spinner = None
        self.pending_tool_cards = []
        self.tick = 0.0
        self.ambient_source = None
        self.caret_source = None
        self.caret_visible = False
        self.thinking_row = None
        self.thinking_label = None
        self.thinking_start = 0.0
        self.welcome_box = None
        self._content_queue = deque()
        self._content_lock = threading.Lock()
        self._content_timer = None
        self._qwen_mode = "qwen3" in str(self.config.get("model", "")).lower()
        self._filter_reasoning = self._qwen_mode
        self._reasoning_buffer = ""

        self.build_ui()

        self.connect("key-press-event", self.on_key)
        self.connect("destroy", self.on_destroy)
        signal.signal(signal.SIGUSR1, self._on_sigusr1)
        signal.signal(signal.SIGTERM, self._on_sigterm)

        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_namespace(self, "niri-ai")
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
        for edge in (
            GtkLayerShell.Edge.TOP,
            GtkLayerShell.Edge.BOTTOM,
            GtkLayerShell.Edge.LEFT,
            GtkLayerShell.Edge.RIGHT,
        ):
            GtkLayerShell.set_anchor(self, edge, True)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.EXCLUSIVE)
        GtkLayerShell.set_exclusive_zone(self, -1)
        monitor = focused_monitor()
        if monitor is not None:
            GtkLayerShell.set_monitor(self, monitor)

        self.show_all()
        self.prompt_entry.grab_focus()
        GLib.timeout_add(140, self._grab_entry_focus)
        GLib.timeout_add(420, self._grab_entry_focus)
        self.start_animations()

    def _grab_entry_focus(self):
        if not self.closing:
            self.prompt_entry.grab_focus()
        return False

    # ── animation clock ───────────────────────────────────────────────────
    def start_animations(self):
        self.backdrop.start()
        self.backdrop.set_opacity(0.0)
        fade_in(self.backdrop, duration=320, easing=ease_out_quint)
        self.card.set_opacity(0.0)
        slide_fade_in(self.card, offset=30, duration=460, delay=30, easing=ease_out_quint)
        if self.welcome_box is not None:
            self.welcome_box.set_opacity(0.0)
            fade_in(self.welcome_box, duration=440, delay=230, easing=ease_out_quint)
        self.ambient_source = GLib.timeout_add(50, self._ambient_tick)

    def _ambient_tick(self):
        self.tick += 0.05
        # Only redraw the tiny active indicators — never a full-screen surface.
        if self.shimmer.active:
            self.shimmer.set_tick(self.tick)
        if self.wave.active:
            self.wave.set_tick(self.tick)
        if self.active_assistant_spinner is not None:
            self.active_assistant_spinner.set_tick(self.tick)
        if self.thinking_row is not None and self.thinking_row.get_visible():
            self.dots.set_tick(self.tick)
            elapsed = max(0.0, time.monotonic() - self.thinking_start)
            if self.thinking_label is not None and self.thinking_label.get_text().startswith("Thinking"):
                self.thinking_label.set_text(f"Thinking  ·  {elapsed:0.1f}s")
        return True

    def _stop_caret_timer_only(self):
        if self.caret_source is not None:
            GLib.source_remove(self.caret_source)
            self.caret_source = None
        if self.active_assistant_label is not None:
            text = self.active_assistant_label.get_text()
            if text.endswith("▌"):
                self.active_assistant_label.set_text(text[:-1])

    def _start_caret(self, label):
        self._stop_caret_timer_only()
        self.active_assistant_label = label
        self.caret_visible = True
        self._apply_caret()
        self.caret_source = GLib.timeout_add(460, self._caret_tick)

    def _apply_caret(self):
        if self.active_assistant_label is None:
            return
        text = self.active_assistant_label.get_text()
        base = text[:-1] if text.endswith("▌") else text
        self.active_assistant_label.set_text(base + ("▌" if self.caret_visible else ""))

    def _caret_tick(self):
        self.caret_visible = not self.caret_visible
        self._apply_caret()
        return True

    def stop_caret(self):
        self._stop_caret_timer_only()
        if self.active_assistant_spinner is not None:
            try:
                self.active_assistant_spinner.hide()
            except Exception:
                pass
        self.active_assistant_label = None
        self.active_assistant_spinner = None

    # ── layout ────────────────────────────────────────────────────────────
    def build_ui(self):
        overlay = Gtk.Overlay()
        overlay.set_hexpand(True)
        overlay.set_vexpand(True)

        self.backdrop = AuroraBackdrop(dim=0.36, glow=0.072, dust=42)
        self.backdrop.set_opacity(0.0)
        overlay.add(self.backdrop)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content.set_hexpand(True)
        content.set_vexpand(True)

        self.card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.card.get_style_context().add_class("ai-card")
        self.card.set_halign(Gtk.Align.CENTER)
        self.card.set_valign(Gtk.Align.CENTER)
        self.card.set_size_request(1000, 690)
        self.card.set_opacity(0.0)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        header.pack_start(PulseOrb(44), False, False, 0)
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        title = Gtk.Label(label="DUCKSHELL AI")
        title.get_style_context().add_class("ai-title")
        title.set_halign(Gtk.Align.START)
        sub = Gtk.Label(label="local reasoning  ·  full shell access")
        sub.get_style_context().add_class("ai-subtitle")
        sub.set_halign(Gtk.Align.START)
        titles.pack_start(title, False, False, 0)
        titles.pack_start(sub, False, False, 0)
        header.pack_start(titles, False, False, 0)

        model = self.config.get("model") or "local"
        self.badge = Gtk.Label(label=f"✦  {model}")
        self.badge.get_style_context().add_class("model-badge")
        self.badge.set_valign(Gtk.Align.CENTER)
        self.badge.set_tooltip_text(
            f"{self.config.get('model')} · local Ollama model · commands run as tuff"
        )
        header.pack_start(self.badge, False, False, 6)

        self.clear_button = Gtk.Button(label="  Clear")
        self.clear_button.get_style_context().add_class("ghost-button")
        self.clear_button.set_relief(Gtk.ReliefStyle.NONE)
        self.clear_button.set_valign(Gtk.Align.CENTER)
        self.clear_button.set_tooltip_text("Clear conversation (Ctrl+L)")
        self.clear_button.connect("clicked", lambda _b: self.clear_conversation())
        header.pack_end(self.clear_button, False, False, 0)

        self.close_button = Gtk.Button(label="✕")
        self.close_button.get_style_context().add_class("close-button")
        self.close_button.set_relief(Gtk.ReliefStyle.NONE)
        self.close_button.set_valign(Gtk.Align.CENTER)
        self.close_button.set_tooltip_text("Close (Esc)")
        self.close_button.connect("clicked", lambda _b: self.animate_close())
        header.pack_end(self.close_button, False, False, 0)
        self.card.pack_start(header, False, False, 0)

        self.shimmer = ShimmerBar()
        self.card.pack_start(self.shimmer, False, False, 0)

        self.scroll = Gtk.ScrolledWindow()
        self.scroll.set_name("transcript-scroll")
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroll.set_vexpand(True)
        self.scroll.set_min_content_height(400)
        self.messages_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.messages_box.get_style_context().add_class("messages-box")
        self.messages_box.set_margin_start(16)
        self.messages_box.set_margin_end(16)
        self.messages_box.set_margin_top(14)
        self.messages_box.set_margin_bottom(14)
        self.scroll.add(self.messages_box)
        self.card.pack_start(self.scroll, True, True, 0)

        self.thinking_row = None
        self.thinking_label = None
        self.dots = ThinkingDots()
        self.build_welcome()

        # Input dock
        self.input_dock = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.input_dock.get_style_context().add_class("input-dock")
        prefix = Gtk.Label(label="›")
        prefix.get_style_context().add_class("prompt-prefix")
        prefix.set_valign(Gtk.Align.CENTER)
        self.input_dock.pack_start(prefix, False, False, 0)

        self.prompt_entry = Gtk.Entry()
        self.prompt_entry.set_name("prompt-entry")
        self.prompt_entry.set_placeholder_text("Ask duckshell to inspect, fix or build something…")
        self.prompt_entry.set_hexpand(True)
        self.prompt_entry.set_valign(Gtk.Align.CENTER)
        self.prompt_entry.connect("activate", lambda _e: self.on_send())
        self.prompt_entry.connect("focus-in-event", lambda *_: self._set_dock_focus(True))
        self.prompt_entry.connect("focus-out-event", lambda *_: self._set_dock_focus(False))
        self.input_dock.pack_start(self.prompt_entry, True, True, 0)

        self.mic_button = Gtk.Button()
        self.mic_button.get_style_context().add_class("mic-button")
        self.mic_button.set_relief(Gtk.ReliefStyle.NONE)
        self.mic_button.set_valign(Gtk.Align.CENTER)
        self.mic_button.set_size_request(46, 40)
        self.mic_button.set_tooltip_text("Record voice → Whisper (Ctrl+M)")
        mic_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        mic_box.set_halign(Gtk.Align.CENTER)
        mic_box.set_valign(Gtk.Align.CENTER)
        self.mic_icon = Gtk.Label(label="")
        self.mic_icon.get_style_context().add_class("mic-icon")
        mic_box.pack_start(self.mic_icon, False, False, 0)
        self.wave = WaveBars()
        self.wave.set_no_show_all(True)
        mic_box.pack_start(self.wave, False, False, 0)
        self.mic_button.add(mic_box)
        self.mic_button.connect("clicked", lambda _b: self.toggle_recording())
        self.input_dock.pack_start(self.mic_button, False, False, 0)

        self.send_button = Gtk.Button()
        self.send_button.get_style_context().add_class("ask-button")
        self.send_button.set_relief(Gtk.ReliefStyle.NONE)
        self.send_button.set_valign(Gtk.Align.CENTER)
        self.send_button.set_size_request(116, 40)
        send_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        send_box.set_halign(Gtk.Align.CENTER)
        send_box.set_valign(Gtk.Align.CENTER)
        self.send_label = Gtk.Label(label="Send")
        self.send_label.get_style_context().add_class("send-label")
        self.send_icon = Gtk.Label(label="")
        self.send_icon.get_style_context().add_class("send-icon")
        send_box.pack_start(self.send_label, False, False, 0)
        send_box.pack_start(self.send_icon, False, False, 0)
        self.send_button.add(send_box)
        self.send_button.connect("clicked", lambda _b: self.on_send_button())
        self.input_dock.pack_start(self.send_button, False, False, 0)
        self.card.pack_start(self.input_dock, False, False, 0)

        hint_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.status_dot = Gtk.Label(label="●")
        self.status_dot.get_style_context().add_class("status-dot")
        hint_row.pack_start(self.status_dot, False, False, 0)
        self.status_label = Gtk.Label(label="Ready")
        self.status_label.set_name("ai-status")
        self.status_label.set_xalign(0.0)
        self.status_label.set_ellipsize(Pango.EllipsizeMode.END)
        hint_row.pack_start(self.status_label, True, True, 0)
        hints = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        hints.set_valign(Gtk.Align.CENTER)
        for key, text in (("↵", "send"), ("esc", "close"), ("ctrl L", "clear"), ("", "whisper")):
            k = Gtk.Label(label=key)
            k.get_style_context().add_class("hint-key")
            t = Gtk.Label(label=text)
            t.get_style_context().add_class("hint-text")
            hints.pack_start(k, False, False, 0)
            hints.pack_start(t, False, False, 0)
            gap = Gtk.Box()
            gap.set_size_request(4, 1)
            hints.pack_start(gap, False, False, 0)
        hint_row.pack_end(hints, False, False, 0)
        self.card.pack_start(hint_row, False, False, 0)

        content.pack_start(self.card, True, True, 0)
        overlay.add_overlay(content)
        self.add(overlay)

    def _set_dock_focus(self, focused):
        ctx = self.input_dock.get_style_context()
        if focused:
            ctx.add_class("focused")
        else:
            ctx.remove_class("focused")
        return False

    # ── welcome / cards ───────────────────────────────────────────────────
    def _make_welcome(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.get_style_context().add_class("welcome")
        box.set_halign(Gtk.Align.CENTER)
        box.set_valign(Gtk.Align.CENTER)
        box.set_margin_top(30)
        box.set_margin_bottom(18)

        box.pack_start(PulseOrb(68), False, False, 0)
        title = Gtk.Label(label="What are we building?")
        title.get_style_context().add_class("welcome-title")
        box.pack_start(title, False, False, 0)
        sub = Gtk.Label(
            label=f"Local {self.config.get('model', 'model')}  ·  can inspect, run and change your system through bash"
        )
        sub.get_style_context().add_class("welcome-sub")
        sub.set_line_wrap(True)
        sub.set_justify(Gtk.Justification.CENTER)
        sub.set_max_width_chars(66)
        box.pack_start(sub, False, False, 4)

        chips = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        chips.set_halign(Gtk.Align.CENTER)
        chips.set_margin_top(14)
        for icon, label, prompt in SUGGESTIONS:
            chip = Gtk.Button()
            chip.get_style_context().add_class("chip")
            chip.set_relief(Gtk.ReliefStyle.NONE)
            chip.set_can_focus(False)
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
            ic = Gtk.Label(label=icon)
            ic.get_style_context().add_class("chip-icon")
            tx = Gtk.Label(label=label)
            tx.get_style_context().add_class("chip-label")
            row.pack_start(ic, False, False, 0)
            row.pack_start(tx, False, False, 0)
            chip.add(row)
            chip.connect("clicked", lambda _b, p=prompt: self.start_prompt(p))
            chips.pack_start(chip, False, False, 0)
        box.pack_start(chips, False, False, 0)
        return box

    def build_welcome(self):
        if self.welcome_box is not None:
            return
        self.welcome_box = self._make_welcome()
        self.messages_box.pack_start(self.welcome_box, False, False, 0)
        self.ensure_thinking_row()
        self.messages_box.show_all()

    def ensure_thinking_row(self):
        if self.thinking_row is not None:
            return
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.get_style_context().add_class("thinking-row")
        row.set_halign(Gtk.Align.START)
        row.set_margin_start(4)
        parent = self.dots.get_parent()
        if parent is not None:
            parent.remove(self.dots)
        row.pack_start(self.dots, False, False, 0)
        self.thinking_label = Gtk.Label(label="Thinking  ·  0.0s")
        self.thinking_label.get_style_context().add_class("thinking-text")
        row.pack_start(self.thinking_label, False, False, 0)
        row.set_no_show_all(True)
        self.thinking_row = row
        self.messages_box.pack_end(row, False, False, 0)
        row.hide()

    def show_thinking(self, text="Thinking"):
        if self.thinking_row is None:
            self.ensure_thinking_row()
        self.thinking_start = time.monotonic()
        if not self.thinking_row.get_visible():
            self.thinking_row.show_all()
            self.thinking_row.set_opacity(0.0)
            fade_in(self.thinking_row, duration=220, delay=60)
        if self.thinking_label is not None:
            self.thinking_label.set_text(f"{text}  ·  0.0s")
        self.request_scroll()

    def hide_thinking(self):
        if self.thinking_row is not None and self.thinking_row.get_visible():
            row = self.thinking_row

            def _hide():
                row.hide()
                row.set_opacity(1.0)

            fade_out(row, duration=140, on_done=_hide)

    def hide_welcome(self):
        if self.welcome_box is None:
            return
        box = self.welcome_box
        self.welcome_box = None

        def _remove():
            parent = box.get_parent()
            if parent is not None:
                parent.remove(box)

        fade_out(box, duration=160, easing=ease_in_cubic, on_done=_remove)

    def request_scroll(self):
        if getattr(self, "_scroll_queued", False):
            return
        self._scroll_queued = True

        def _do():
            self._scroll_queued = False
            scroll_to_bottom(self.scroll, 190)
            return False

        GLib.timeout_add(90, _do)

    def _wrap_label(self, text="", max_chars=84, css_class=None):
        label = Gtk.Label(label=text)
        label.set_line_wrap(True)
        label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        label.set_xalign(0.0)
        label.set_yalign(0.0)
        label.set_max_width_chars(max_chars)
        label.set_selectable(True)
        if css_class:
            label.get_style_context().add_class(css_class)
        return label

    def _append_message_widget(self, widget):
        if self.thinking_row is not None:
            self.messages_box.pack_start(widget, False, False, 0)
            self.messages_box.reorder_child(self.thinking_row, -1)
        else:
            self.messages_box.pack_start(widget, False, False, 0)
        widget.show_all()

    def add_user_message(self, text):
        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        outer.set_hexpand(True)
        bubble = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        bubble.get_style_context().add_class("msg-user")
        bubble.set_halign(Gtk.Align.END)
        eyebrow = Gtk.Label(label="YOU")
        eyebrow.get_style_context().add_class("eyebrow")
        eyebrow.set_halign(Gtk.Align.END)
        bubble.pack_start(eyebrow, False, False, 0)
        body = self._wrap_label(text, max_chars=68, css_class="msg-user-text")
        bubble.pack_start(body, False, False, 0)
        outer.pack_end(bubble, False, False, 0)
        self._append_message_widget(outer)
        fade_in(outer, duration=220, delay=20, easing=ease_out_quint)
        self.request_scroll()
        return outer

    def add_assistant_card(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        outer.set_hexpand(True)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.get_style_context().add_class("msg-assistant")
        card.set_halign(Gtk.Align.START)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        card.pack_start(header, False, False, 0)
        orb = PulseOrb(22, phase=0.4, animate=False)
        header.pack_start(orb, False, False, 0)
        name = Gtk.Label(label="DUCKSHELL")
        name.get_style_context().add_class("assistant-name")
        header.pack_start(name, False, False, 0)
        spinner = ThinkingDots()
        header.pack_start(spinner, False, False, 2)
        label = self._wrap_label("", max_chars=86, css_class="assistant-text")
        card.pack_start(label, False, False, 0)
        outer.pack_start(card, False, False, 0)
        self._append_message_widget(outer)
        fade_in(outer, duration=240, delay=10, easing=ease_out_quint)
        self.request_scroll()
        return label, spinner

    def add_tool_card(self, command):
        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        outer.set_hexpand(True)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        card.get_style_context().add_class("tool-card")
        card.set_halign(Gtk.Align.FILL)
        card.set_hexpand(True)

        head = Gtk.Button()
        head.get_style_context().add_class("tool-head")
        head.set_relief(Gtk.ReliefStyle.NONE)
        head.set_can_focus(True)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        badge = Gtk.Label(label="RUN")
        badge.get_style_context().add_class("tool-badge")
        row.pack_start(badge, False, False, 0)
        cmd = Gtk.Label(label=command)
        cmd.get_style_context().add_class("tool-command")
        cmd.set_ellipsize(Pango.EllipsizeMode.END)
        cmd.set_xalign(0.0)
        cmd.set_hexpand(True)
        row.pack_start(cmd, True, True, 0)
        chevron = Gtk.Label(label="▸")
        chevron.get_style_context().add_class("tool-chevron")
        row.pack_end(chevron, False, False, 0)
        head.add(row)

        revealer = Gtk.Revealer()
        revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        revealer.set_transition_duration(260)
        revealer.set_reveal_child(False)
        output = Gtk.Label(label="")
        output.get_style_context().add_class("tool-output")
        output.set_line_wrap(True)
        output.set_line_wrap_mode(Pango.WrapMode.CHAR)
        output.set_xalign(0.0)
        output.set_yalign(0.0)
        output.set_selectable(True)
        output.set_margin_top(6)
        output.set_margin_start(2)
        output.set_margin_end(2)
        output.set_margin_bottom(2)
        revealer.add(output)
        card.pack_start(head, False, False, 0)
        card.pack_start(revealer, False, False, 0)
        outer.pack_start(card, True, True, 0)

        state = {"revealer": revealer, "output": output, "chevron": chevron, "open": False}

        def toggle(_b=None):
            opening = not revealer.get_reveal_child()
            revealer.set_reveal_child(opening)
            state["open"] = opening
            chevron.set_text("▾" if opening else "▸")
            GLib.timeout_add(40, lambda: (self.request_scroll(), False)[1])

        head.connect("clicked", toggle)
        self._append_message_widget(outer)
        revealer.set_reveal_child(False)
        revealer.hide()
        fade_in(outer, duration=230, delay=10, easing=ease_out_quint)
        self.pending_tool_cards.append(state)
        self.request_scroll()
        return state

    def add_error_card(self, text):
        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        outer.set_hexpand(True)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        card.get_style_context().add_class("msg-error")
        card.set_halign(Gtk.Align.START)
        eyebrow = Gtk.Label(label="ERROR")
        eyebrow.get_style_context().add_class("eyebrow-error")
        eyebrow.set_halign(Gtk.Align.START)
        card.pack_start(eyebrow, False, False, 0)
        body = self._wrap_label(text, max_chars=86, css_class="error-text")
        card.pack_start(body, False, False, 0)
        outer.pack_start(card, False, False, 0)
        self._append_message_widget(outer)
        fade_in(outer, duration=220, delay=10, easing=ease_out_quint)
        self.request_scroll()
        return outer

    def add_muted_note(self, text):
        label = Gtk.Label(label=text)
        label.get_style_context().add_class("muted-note")
        label.set_halign(Gtk.Align.START)
        label.set_margin_start(4)
        self._append_message_widget(label)
        fade_in(label, duration=200, delay=10)
        self.request_scroll()
        return label

    # ── threading helpers ─────────────────────────────────────────────────
    @staticmethod
    def schedule(func, *args):
        GLib.idle_add(lambda: (func(*args), False)[1])

    def set_status(self, text):
        self.status_label.set_text(text)

    # ── send / cancel / workers ───────────────────────────────────────────
    def on_send_button(self):
        if self.busy:
            self.cancel_current()
        else:
            self.on_send()

    def on_send(self):
        if self.busy:
            return
        prompt = self.prompt_entry.get_text().strip()
        if not prompt:
            return
        self.start_prompt(prompt)

    def start_prompt(self, prompt):
        if self.busy:
            return
        self.prompt_entry.set_text("")
        self.busy = True
        self.cancel_requested = False
        self.assistant_active = False
        self.hide_welcome()
        self.add_user_message(prompt)
        self.set_busy_ui(True)
        self.set_status(f"Thinking with {self.config['model']}…")
        self.show_thinking("Thinking")
        threading.Thread(target=self.agent_worker, args=(prompt,), daemon=True).start()

    def cancel_current(self):
        if not self.busy:
            return
        self.cancel_requested = True
        self.set_status("Stopping…")

    def set_busy_ui(self, busy):
        ctx = self.send_button.get_style_context()
        if busy:
            self.send_label.set_text("Stop")
            self.send_icon.set_text("")
            ctx.add_class("stop")
            self.send_button.set_sensitive(True)
            self.mic_button.set_sensitive(False)
            self.shimmer.set_active(True)
            self.status_dot.get_style_context().add_class("busy")
        else:
            self.send_label.set_text("Send")
            self.send_icon.set_text("")
            ctx.remove_class("stop")
            self.send_button.set_sensitive(True)
            self.mic_button.set_sensitive(True)
            self.shimmer.set_active(False)
            self.status_dot.get_style_context().remove_class("busy")

    def enqueue_content(self, text):
        """Thread-safe token batching: coalesce chunks to ~55 ms UI updates.

        Qwen3 runs with think disabled for speed; it may still emit an inline
        ``…</think>`` preamble. Keep that out of the visible transcript.
        """
        with self._content_lock:
            if self._filter_reasoning:
                self._reasoning_buffer += text
                marker = "<" + "/think>"
                if marker in self._reasoning_buffer:
                    tail = self._reasoning_buffer.split(marker, 1)[1].lstrip("\n")
                    self._reasoning_buffer = ""
                    self._filter_reasoning = False
                    if tail:
                        self._content_queue.append(tail)
                # No visible content until the reasoning closes.
            else:
                self._content_queue.append(text)
            has_visible = bool(self._content_queue)
            schedule = has_visible and self._content_timer is None
            if schedule:
                self._content_timer = GLib.timeout_add(55, self._flush_content)

    def _flush_content(self):
        with self._content_lock:
            chunks = []
            while self._content_queue:
                chunks.append(self._content_queue.popleft())
            self._content_timer = None
        if chunks:
            self.ui_content("".join(chunks))
        return False

    def _reset_reasoning_filter(self):
        with self._content_lock:
            self._reasoning_buffer = ""
            self._filter_reasoning = self._qwen_mode

    def _flush_reasoning_tail(self):
        """If a model answered without a closing think tag, show it at end."""
        with self._content_lock:
            if self._filter_reasoning and self._reasoning_buffer.strip():
                self._content_queue.append(self._reasoning_buffer)
                self._reasoning_buffer = ""
                self._filter_reasoning = False
        self._flush_content()

    def ui_content(self, text):
        if not text:
            return
        if not self.assistant_active:
            self.hide_thinking()
            label, spinner = self.add_assistant_card()
            self.active_assistant_spinner = spinner
            self._start_caret(label)
            self.active_assistant_label.set_text(text + ("▌" if self.caret_visible else ""))
            self.assistant_active = True
            self.set_status("Writing…")
        else:
            current = self.active_assistant_label.get_text()
            if current.endswith("▌"):
                current = current[:-1]
            self.active_assistant_label.set_text(
                current + text + ("▌" if self.caret_visible else "")
            )
        self.request_scroll()

    def ui_thinking(self, _text):
        pass

    def ui_tool_start(self, command):
        self._flush_content()
        self._reset_reasoning_filter()
        self.stop_caret()
        self.hide_thinking()
        self.assistant_active = False
        self.add_tool_card(command)
        self.set_status(f"Running: {command[:60]}")

    def ui_tool_output(self, output):
        if not self.pending_tool_cards:
            return
        state = self.pending_tool_cards.pop(0)
        preview = output if len(output) <= 3000 else output[:2000] + "\n… [truncated] …\n" + output[-600:]
        state["output"].set_text(preview)
        revealer = state["revealer"]
        revealer.show_all()
        revealer.set_reveal_child(True)
        state["open"] = True
        state["chevron"].set_text("▾")
        self.request_scroll()

    def ui_tool_limit(self):
        self.add_muted_note("Reached the tool round limit.")

    def ui_error(self, text):
        self._flush_content()
        self._reset_reasoning_filter()
        self.stop_caret()
        self.hide_thinking()
        self.assistant_active = False
        self.add_error_card(text)

    def ui_cancelled(self):
        self._flush_content()
        self._reset_reasoning_filter()
        self.stop_caret()
        self.hide_thinking()
        self.assistant_active = False
        self.add_muted_note("Request stopped.")

    def ui_done(self):
        self._flush_reasoning_tail()
        self._flush_content()
        self._reset_reasoning_filter()
        self.busy = False
        self.stop_caret()
        self.hide_thinking()
        self.assistant_active = False
        self.set_busy_ui(False)
        self.set_status("Ready")
        self.prompt_entry.grab_focus()

    def agent_worker(self, prompt):
        config = self.config
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ]
        max_rounds = max(1, int(config.get("max_tool_rounds", 6)))
        try:
            for round_index in range(max_rounds + 1):
                if self.cancel_requested:
                    raise CancelledError()
                self.schedule(
                    self.set_status,
                    f"Thinking with {config['model']}…"
                    + (f"  ·  round {round_index + 1}/{max_rounds + 1}" if round_index else ""),
                )
                message = call_ollama(
                    config,
                    messages,
                    on_content=self.enqueue_content,
                    on_thinking=self.ui_thinking,
                    should_cancel=lambda: self.cancel_requested,
                )
                messages.append(message)
                calls = message.get("tool_calls") or []
                if not calls:
                    if not message.get("content"):
                        self.schedule(self.ui_content, "(no answer)")
                    break
                for call in calls:
                    if self.cancel_requested:
                        raise CancelledError()
                    function = call.get("function", {}) if isinstance(call, dict) else {}
                    name = function.get("name", "run_command")
                    arguments = function.get("arguments", {})
                    if isinstance(arguments, str):
                        try:
                            arguments = json.loads(arguments)
                        except Exception:
                            arguments = {"command": arguments}
                    command = arguments.get("command", "") if isinstance(arguments, dict) else ""
                    self.schedule(self.ui_tool_start, command)
                    self.schedule(self.set_status, f"Running: {command[:70]}")
                    output = execute_tool(name, arguments)
                    self.schedule(self.ui_tool_output, output)
                    messages.append({"role": "tool", "tool_name": name, "content": output})
                    if self.cancel_requested:
                        raise CancelledError()
                if self.cancel_requested:
                    raise CancelledError()
                self.schedule(self.set_status, "Waiting for model…")
                self.schedule(self.show_thinking, "Thinking")
            else:
                self.schedule(self.ui_tool_limit)
        except CancelledError:
            self.schedule(self.ui_cancelled)
        except Exception as exc:
            self.schedule(self.ui_error, str(exc))
        finally:
            self.schedule(self.ui_done)

    # ── clear / close ─────────────────────────────────────────────────────
    def clear_conversation(self):
        if self.busy:
            self.set_status("Stop the current request first")
            return
        if self.recording:
            self.stop_recording(send=False)
        self.stop_caret()
        self.hide_thinking()
        self.assistant_active = False
        self.pending_tool_cards.clear()

        def _after():
            for child in list(self.messages_box.get_children()):
                self.messages_box.remove(child)
            self.welcome_box = None
            self.thinking_row = None
            self.thinking_label = None
            self.messages_box.set_opacity(1.0)
            self.build_welcome()
            if self.welcome_box is not None:
                self.welcome_box.set_opacity(0.0)
                fade_in(self.welcome_box, duration=340, easing=ease_out_quint)
            self.set_status("Ready")
            self.prompt_entry.grab_focus()

        fade_out(self.messages_box, duration=140, easing=ease_in_cubic, on_done=_after)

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

    def on_key(self, _widget, event):
        keyval = event.keyval
        state = event.state & Gtk.accelerator_get_default_mod_mask()
        if keyval == Gdk.KEY_Escape:
            if self.recording:
                self.stop_recording(send=False)
            self.animate_close()
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self.on_send()
            return True
        if state & Gdk.ModifierType.CONTROL_MASK and keyval in (Gdk.KEY_l, Gdk.KEY_L):
            self.clear_conversation()
            return True
        if state & Gdk.ModifierType.CONTROL_MASK and keyval in (Gdk.KEY_m, Gdk.KEY_M):
            self.toggle_recording()
            return True
        if state & Gdk.ModifierType.CONTROL_MASK and keyval == Gdk.KEY_u:
            self.prompt_entry.set_text("")
            return True
        # Never let a focused button swallow typing: redirect printable keys.
        if (
            self.get_focus() is not self.prompt_entry
            and not (state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.MOD1_MASK | Gdk.ModifierType.SUPER_MASK))
            and event.string
            and len(event.string) == 1
            and event.string.isprintable()
            and keyval not in (Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab, Gdk.KEY_BackSpace, Gdk.KEY_Delete)
        ):
            self.prompt_entry.grab_focus()
            pos = self.prompt_entry.get_position()
            self.prompt_entry.insert_text(event.string, pos)
            return True
        return False

    def on_destroy(self, _widget):
        if self.ambient_source is not None:
            GLib.source_remove(self.ambient_source)
            self.ambient_source = None
        if self.caret_source is not None:
            GLib.source_remove(self.caret_source)
            self.caret_source = None
        if self.record_proc is not None:
            try:
                self.record_proc.terminate()
            except Exception:
                pass
        self.backdrop.stop()
        Gtk.main_quit()

    def animate_close(self, on_done=None):
        if self.closing:
            return
        self.closing = True
        if self.recording:
            self.stop_recording(send=False)
        self.cancel_requested = True
        self.stop_caret()
        self.shimmer.set_active(False)
        self.backdrop.stop()
        state = {"card_done": False, "bg_done": False, "finished": False}

        def finish():
            if state["finished"]:
                return
            state["finished"] = True
            if on_done is not None:
                on_done()
            self.destroy()

        def mark(key):
            state[key] = True
            if state["card_done"] and state["bg_done"]:
                finish()

        fade_out(self.backdrop, duration=190, easing=ease_in_cubic, on_done=lambda: mark("bg_done"))
        slide_fade_out(
            self.card,
            offset=-20,
            duration=180,
            easing=ease_in_cubic,
            on_done=lambda: mark("card_done"),
        )

    # ── voice ─────────────────────────────────────────────────────────────
    def toggle_recording(self):
        if self.busy:
            return
        if self.recording:
            self.stop_recording(send=True)
        else:
            self.start_recording()

    def _set_recording_ui(self, active):
        ctx = self.mic_button.get_style_context()
        if active:
            self.mic_icon.hide()
            self.wave.set_no_show_all(False)
            self.wave.show_all()
            self.wave.set_active(True)
            ctx.add_class("recording")
        else:
            self.wave.set_active(False)
            self.wave.hide()
            self.mic_icon.show_all()
            ctx.remove_class("recording")

    def start_recording(self):
        try:
            os.unlink(REC_FILE)
        except OSError:
            pass
        if shutil.which("parecord"):
            argv = ["parecord", "--channels=1", "--rate=16000", "--format=s16le", "--file-format=wav", REC_FILE]
        elif shutil.which("pw-record"):
            argv = ["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16", REC_FILE]
        elif shutil.which("ffmpeg"):
            argv = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "pulse", "-i", "default", "-ac", "1", "-ar", "16000", REC_FILE]
        else:
            self.add_error_card("Voice unavailable: install parecord or pw-record.")
            return
        try:
            self.record_proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
            )
        except Exception as exc:
            self.add_error_card(f"Voice unavailable: {exc}")
            return
        self.recording = True
        self._set_recording_ui(True)
        self.set_status("Listening… click the waveform to stop")
        GLib.timeout_add(700, self._check_recording_started)

    def _check_recording_started(self):
        if self.recording and self.record_proc is not None and self.record_proc.poll() is not None:
            error = ""
            try:
                error = (self.record_proc.stderr.read() or "").strip()
            except Exception:
                pass
            self.recording = False
            self._set_recording_ui(False)
            self.add_error_card(
                f"Voice unavailable — no microphone or capture backend error. {error[:200]}"
            )
            self.set_status("Ready")
        return False

    def stop_recording(self, send=True):
        if not self.recording:
            return
        self.recording = False
        self._set_recording_ui(False)
        proc = self.record_proc
        self.record_proc = None
        if proc is not None:
            try:
                proc.send_signal(signal.SIGINT)
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.terminate()
                    proc.wait(timeout=1)
                except Exception:
                    pass
        if not os.path.isfile(REC_FILE) or os.path.getsize(REC_FILE) < 256:
            self.add_error_card("Voice unavailable — no audio was captured.")
            self.set_status("Ready")
            return
        self.set_status("Transcribing with Whisper…")
        self.show_thinking("Transcribing")
        threading.Thread(target=self.transcribe_worker, args=(send,), daemon=True).start()

    def transcribe_worker(self, send):
        model = self.config.get("whisper_model", DEFAULTS["whisper_model"])
        if not os.path.isfile(model):
            self.schedule(self.voice_done, None, f"Whisper model not found: {model}", send)
            return
        if not shutil.which("whisper-cli"):
            self.schedule(self.voice_done, None, "whisper-cli is not installed", send)
            return
        try:
            proc = subprocess.run(
                ["whisper-cli", "-m", model, "-f", REC_FILE, "-nt", "-np", "-l", "en", "-t", "8"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=180,
            )
            if proc.returncode != 0:
                raise RuntimeError((proc.stderr or proc.stdout).strip()[-300:])
            lines = []
            for line in proc.stdout.splitlines():
                line = line.strip()
                if not line or line.startswith("whisper_") or line.startswith("system_info"):
                    continue
                if line.startswith("[") and line.endswith("]"):
                    continue
                lines.append(line)
            text = " ".join(lines)
            text = re.sub(r"\[[^\]]*\]", "", text)
            text = re.sub(r"\s+", " ", text).strip()
            if not text:
                self.schedule(self.voice_done, None, "No speech detected", send)
            else:
                self.schedule(self.voice_done, text, None, send)
        except Exception as exc:
            self.schedule(self.voice_done, None, str(exc), send)

    def voice_done(self, text, error, auto_send):
        self.hide_thinking()
        if error:
            self.add_error_card(f"Voice error: {error}")
            self.set_status("Ready")
            return False
        self.prompt_entry.set_text(text)
        self.set_status("Transcribed — sending…" if auto_send else f"Transcribed: {text[:70]}")
        if auto_send and self.config.get("voice_auto_send", True):
            self.on_send()
        self.prompt_entry.grab_focus()
        return False


def main():
    try:
        with open(PIDFILE, "w") as handle:
            handle.write(str(os.getpid()))
    except Exception:
        pass
    AssistantApp()
    try:
        Gtk.main()
    finally:
        try:
            os.unlink(PIDFILE)
        except OSError:
            pass


if __name__ == "__main__":
    main()
