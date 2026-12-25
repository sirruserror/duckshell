"""duckshell — shared crosshair config + Cairo drawing helpers."""
import json
import math
import os

HOME = os.path.expanduser("~")
CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "niri-crosshair"
)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
PIDFILE = os.path.join(RUNTIME_DIR, "niri-crosshair.pid")
LOCKFILE = os.path.join(RUNTIME_DIR, "niri-crosshair.lock")

STYLES = ["cross", "dot", "circle", "cross_dot"]
STYLE_LABELS = {
    "cross": "Cross",
    "dot": "Dot",
    "circle": "Circle",
    "cross_dot": "Cross + dot",
}

DEFAULT_CONFIG = {
    "enabled": False,
    "style": "cross",
    "size": 14,
    "thickness": 2,
    "gap": 4,
    "dot_radius": 2,
    "offset_x": 0,
    "offset_y": 0,
    "opacity": 0.9,
    "color": "#ffffff",
    "outline": True,
}


def clamp(value, lo, hi):
    return lo if value < lo else hi if value > hi else value


def normalize_config(data):
    cfg = dict(DEFAULT_CONFIG)
    if isinstance(data, dict):
        for key in cfg:
            if key in data:
                cfg[key] = data[key]
    cfg["enabled"] = bool(cfg.get("enabled", False))
    if cfg.get("style") not in STYLES:
        cfg["style"] = "cross"
    try:
        cfg["size"] = int(clamp(int(cfg["size"]), 4, 64))
    except Exception:
        cfg["size"] = DEFAULT_CONFIG["size"]
    try:
        cfg["thickness"] = int(clamp(int(cfg["thickness"]), 1, 8))
    except Exception:
        cfg["thickness"] = DEFAULT_CONFIG["thickness"]
    try:
        cfg["gap"] = int(clamp(int(cfg["gap"]), 0, 32))
    except Exception:
        cfg["gap"] = DEFAULT_CONFIG["gap"]
    try:
        cfg["dot_radius"] = int(clamp(int(cfg["dot_radius"]), 1, 12))
    except Exception:
        cfg["dot_radius"] = DEFAULT_CONFIG["dot_radius"]
    try:
        cfg["offset_x"] = int(clamp(int(cfg["offset_x"]), -64, 64))
    except Exception:
        cfg["offset_x"] = 0
    try:
        cfg["offset_y"] = int(clamp(int(cfg["offset_y"]), -64, 64))
    except Exception:
        cfg["offset_y"] = 0
    try:
        opacity = float(cfg["opacity"])
        if opacity > 1.0:
            opacity /= 100.0
        cfg["opacity"] = clamp(opacity, 0.1, 1.0)
    except Exception:
        cfg["opacity"] = DEFAULT_CONFIG["opacity"]
    color = str(cfg.get("color") or "#ffffff").strip()
    if not _valid_hex(color):
        color = "#ffffff"
    cfg["color"] = color.lower()
    cfg["outline"] = bool(cfg.get("outline", True))
    return cfg


def _valid_hex(value):
    if not value.startswith("#"):
        return False
    body = value[1:]
    if len(body) == 3:
        return all(ch in "0123456789abcdefABCDEF" for ch in body)
    if len(body) == 6:
        return all(ch in "0123456789abcdefABCDEF" for ch in body)
    return False


def load_config(path=None):
    path = path or CONFIG_PATH
    try:
        with open(path) as handle:
            return normalize_config(json.load(handle))
    except Exception:
        return dict(DEFAULT_CONFIG)


def save_config(cfg, path=None):
    path = path or CONFIG_PATH
    cfg = normalize_config(cfg)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as handle:
        json.dump(cfg, handle, indent=2, sort_keys=True)
        handle.write("\n")
    os.replace(tmp, path)
    return cfg


def parse_hex(value):
    """Return (r, g, b) floats in 0..1 for #rgb / #rrggbb."""
    value = str(value or "#ffffff").strip()
    if not _valid_hex(value):
        return (1.0, 1.0, 1.0)
    body = value[1:]
    if len(body) == 3:
        body = "".join(ch * 2 for ch in body)
    return (
        int(body[0:2], 16) / 255.0,
        int(body[2:4], 16) / 255.0,
        int(body[4:6], 16) / 255.0,
    )


def rgb_to_hex(r, g, b):
    def byte(v):
        return max(0, min(255, int(round(float(v) * 255.0))))
    return f"#{byte(r):02x}{byte(g):02x}{byte(b):02x}"


def draw_crosshair(cr, cfg, cx, cy):
    """Draw the crosshair shape centered at (cx, cy) with optional outline."""
    cfg = normalize_config(cfg)
    alpha = float(cfg["opacity"])
    color = parse_hex(cfg["color"])
    style = cfg["style"]
    size = float(cfg["size"])
    thickness = float(cfg["thickness"])
    gap = float(cfg["gap"])
    dot_radius = float(cfg["dot_radius"])
    cx += float(cfg["offset_x"])
    cy += float(cfg["offset_y"])

    def paint(rgb, extra):
        cr.set_source_rgba(rgb[0], rgb[1], rgb[2], alpha)
        line_width = max(1.0, thickness + extra * 2.0)
        cr.set_line_width(line_width)
        cr.set_line_cap(1)  # cairo.LINE_CAP_ROUND
        if style in ("cross", "cross_dot"):
            cr.move_to(cx - gap - size, cy)
            cr.line_to(cx - gap, cy)
            cr.move_to(cx + gap, cy)
            cr.line_to(cx + gap + size, cy)
            cr.move_to(cx, cy - gap - size)
            cr.line_to(cx, cy - gap)
            cr.move_to(cx, cy + gap)
            cr.line_to(cx, cy + gap + size)
            cr.stroke()
        if style == "circle":
            cr.new_sub_path()
            cr.arc(cx, cy, max(1.0, size), 0.0, math.pi * 2.0)
            cr.stroke()
        if style in ("dot", "cross_dot"):
            radius = max(1.0, dot_radius + extra)
            cr.new_sub_path()
            cr.arc(cx, cy, radius, 0.0, math.pi * 2.0)
            cr.fill()

    if cfg.get("outline", True):
        paint((0.0, 0.0, 0.0), 1.0)
    paint(color, 0.0)
