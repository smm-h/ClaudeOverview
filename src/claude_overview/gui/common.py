"""Shared helpers and constants for the GTK4 GUI.

Consolidates utilities that were duplicated across app.py and detail_panel.py.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone

import gi

gi.require_version("Gtk", "4.0")

import cairo  # noqa: E402
from gi.repository import Gtk  # noqa: E402

from claude_overview.state.schema import EffectiveStatus  # noqa: E402

# Map EffectiveStatus to (icon_name, css_class).
_STATUS_STYLE: dict[EffectiveStatus, tuple[str, str]] = {
    EffectiveStatus.RUNNING: ("media-record-symbolic", "success"),
    EffectiveStatus.PAUSED: ("media-record-symbolic", "accent"),
    EffectiveStatus.STALE: ("media-record-symbolic", "warning"),
    EffectiveStatus.ENDED: ("media-record-symbolic", "dim-label"),
    EffectiveStatus.UNMANAGED: ("radio-mixed-symbolic", "dim-label"),
}


def relative_age(iso_timestamp: str) -> str:
    """Convert an ISO 8601 timestamp to a human-readable relative age.

    Returns strings like "just now", "3m ago", "2h ago", "5d ago", "2w ago".
    Returns "" if the timestamp is empty or unparseable.
    """
    if not iso_timestamp:
        return ""
    try:
        dt = datetime.fromisoformat(iso_timestamp)
        # Ensure timezone-aware comparison.
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = datetime.now(timezone.utc) - dt
        seconds = int(delta.total_seconds())
    except (ValueError, TypeError):
        return ""

    if seconds < 60:
        return "just now"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m ago"
    hours = minutes // 60
    if hours < 24:
        return f"{hours}h ago"
    days = hours // 24
    if days < 7:
        return f"{days}d ago"
    weeks = days // 7
    return f"{weeks}w ago"


def status_icon(status: EffectiveStatus) -> Gtk.Image:
    """Return a colored symbolic icon representing the session status."""
    icon_name, css_class = _STATUS_STYLE.get(
        status, ("radio-symbolic", "dim-label")
    )
    image = Gtk.Image.new_from_icon_name(icon_name)
    image.add_css_class(css_class)
    return image


# -- Minimap widget ------------------------------------------------------------

# Window fill colors keyed by EffectiveStatus: (r, g, b, a).
_MINIMAP_WIN_COLORS: dict[EffectiveStatus, tuple[float, float, float, float]] = {
    EffectiveStatus.RUNNING: (0.35, 0.75, 0.35, 0.8),
    EffectiveStatus.PAUSED: (0.35, 0.55, 0.85, 0.8),
}
_MINIMAP_WIN_COLOR_DEFAULT = (0.5, 0.5, 0.5, 0.5)

# Fixed pixel dimensions for the minimap widget.
_MINIMAP_WIDTH = 48
_MINIMAP_HEIGHT = 32
_MINIMAP_PAD = 1  # padding inside the drawing area
_MINIMAP_CORNER_RADIUS = 2  # rounded-corner radius for monitor outlines


def _rounded_rect(
    ctx: cairo.Context, x: float, y: float, w: float, h: float, r: float
) -> None:
    """Add a rounded-rectangle sub-path to *ctx*.

    Uses arcs at each corner. If the rectangle is too small for the
    requested radius, the radius is clamped.
    """
    r = min(r, w / 2, h / 2)
    if r <= 0:
        ctx.rectangle(x, y, w, h)
        return
    ctx.new_sub_path()
    ctx.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    ctx.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    ctx.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    ctx.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    ctx.close_path()


def build_minimap(
    monitors: list[dict],
    win_rect: dict | None,
    status: EffectiveStatus,
) -> Gtk.DrawingArea:
    """Create a tiny monitor-layout diagram showing the session's window position.

    Parameters
    ----------
    monitors:
        List of monitor dicts from ``get_monitors()``, each containing
        ``x, y, width, height`` (logical pixels) and ``scale``.
    win_rect:
        Dict with ``x, y, width, height`` for the session window in
        *logical* pixels (already divided by monitor scale), or ``None``
        if the window position is unknown.
    status:
        The session's effective status -- determines the fill color of
        the window rectangle.

    Returns a ``Gtk.DrawingArea`` sized 48x32 (or 0x0 when no monitors
    are available).
    """
    da = Gtk.DrawingArea()
    da.set_valign(Gtk.Align.CENTER)

    if not monitors or win_rect is None:
        # Nothing useful to draw -- hide the widget.
        da.set_size_request(0, 0)
        return da

    da.set_size_request(_MINIMAP_WIDTH, _MINIMAP_HEIGHT)

    # When physical monitor sizes (mm) are available, use them so that a
    # 27" external monitor looks visually bigger than a 14" laptop.
    # We rebuild positions edge-to-edge in mm space: each monitor keeps
    # its mm width/height, and its position is computed so that edges
    # that were adjacent in logical space remain adjacent in mm space.
    # Window rects are mapped proportionally within their host monitor.
    has_mm = all(m.get("width_mm") and m.get("height_mm") for m in monitors)
    if has_mm:
        # Build per-monitor mm_per_px ratios for proportional window mapping.
        mm_info: list[dict] = []
        for m in monitors:
            mm_info.append({
                "lx": m["x"], "ly": m["y"],
                "lw": m["width"], "lh": m["height"],
                "pw": m["width_mm"], "ph": m["height_mm"],
                "sx": m["width_mm"] / m["width"],
                "sy": m["height_mm"] / m["height"],
            })

        # Rebuild positions: for each monitor, find which logical edge
        # it shares with another monitor and compute mm offset from that
        # neighbor's mm edge.  Sort by logical position so we process
        # top-left first and accumulate outward.
        mm_info.sort(key=lambda mi: (mi["ly"], mi["lx"]))
        mm_pos: list[tuple[float, float]] = [(0.0, 0.0)] * len(mm_info)
        placed = {0}
        mm_pos[0] = (0.0, 0.0)
        for i in range(len(mm_info)):
            if i in placed:
                continue
            mi = mm_info[i]
            for j in placed:
                mj = mm_info[j]
                # Check if mi is directly below mj.
                if (abs(mi["ly"] - (mj["ly"] + mj["lh"])) < 2
                        and abs(mi["lx"] - mj["lx"]) < mi["lw"]):
                    mm_pos[i] = (mm_pos[j][0], mm_pos[j][1] + mj["ph"])
                    placed.add(i)
                    break
                # Check if mi is directly right of mj.
                if (abs(mi["lx"] - (mj["lx"] + mj["lw"])) < 2
                        and abs(mi["ly"] - mj["ly"]) < mi["lh"]):
                    mm_pos[i] = (mm_pos[j][0] + mj["pw"], mm_pos[j][1])
                    placed.add(i)
                    break
                # Check if mi is directly above mj.
                if (abs(mj["ly"] - (mi["ly"] + mi["lh"])) < 2
                        and abs(mi["lx"] - mj["lx"]) < mi["lw"]):
                    mm_pos[i] = (mm_pos[j][0], mm_pos[j][1] - mi["ph"])
                    placed.add(i)
                    break
                # Check if mi is directly left of mj.
                if (abs(mj["lx"] - (mi["lx"] + mi["lw"])) < 2
                        and abs(mi["ly"] - mj["ly"]) < mi["lh"]):
                    mm_pos[i] = (mm_pos[j][0] - mi["pw"], mm_pos[j][1])
                    placed.add(i)
                    break
            if i not in placed:
                # Fallback: use avg scale for unplaceable monitors.
                avg_sx = sum(mi["sx"] for mi in mm_info) / len(mm_info)
                mm_pos[i] = (mi["lx"] * avg_sx, mi["ly"] * avg_sx)
                placed.add(i)

        monitor_rects = [
            (mm_pos[i][0], mm_pos[i][1], mm_info[i]["pw"], mm_info[i]["ph"])
            for i in range(len(mm_info))
        ]

        # Map window rect proportionally within its host monitor.
        wr = None
        if win_rect is not None:
            wcx = win_rect["x"] + win_rect["width"] / 2
            wcy = win_rect["y"] + win_rect["height"] / 2
            for i, mi in enumerate(mm_info):
                if (mi["lx"] <= wcx < mi["lx"] + mi["lw"]
                        and mi["ly"] <= wcy < mi["ly"] + mi["lh"]):
                    wr = (
                        mm_pos[i][0] + (win_rect["x"] - mi["lx"]) * mi["sx"],
                        mm_pos[i][1] + (win_rect["y"] - mi["ly"]) * mi["sy"],
                        win_rect["width"] * mi["sx"],
                        win_rect["height"] * mi["sy"],
                    )
                    break
            if wr is None:
                # Window not inside any monitor -- use first monitor's scale.
                s = mm_info[0]["sx"]
                wr = (
                    win_rect["x"] * s, win_rect["y"] * s,
                    win_rect["width"] * s, win_rect["height"] * s,
                )
    else:
        # Fallback: use logical pixel dimensions directly.
        monitor_rects = [
            (m["x"], m["y"], m["width"], m["height"]) for m in monitors
        ]
        wr = (
            win_rect["x"], win_rect["y"],
            win_rect["width"], win_rect["height"],
        ) if win_rect is not None else None

    # Pre-compute the bounding box of the entire layout so the draw
    # callback can scale everything to fit.
    bbox_x1 = min(r[0] for r in monitor_rects)
    bbox_y1 = min(r[1] for r in monitor_rects)
    bbox_x2 = max(r[0] + r[2] for r in monitor_rects)
    bbox_y2 = max(r[1] + r[3] for r in monitor_rects)
    bbox_w = bbox_x2 - bbox_x1 or 1
    bbox_h = bbox_y2 - bbox_y1 or 1

    # Uniform scale factor to fit the layout inside the padded area.
    avail_w = _MINIMAP_WIDTH - 2 * _MINIMAP_PAD
    avail_h = _MINIMAP_HEIGHT - 2 * _MINIMAP_PAD
    scale = min(avail_w / bbox_w, avail_h / bbox_h)

    # Centering offsets so the layout is centered within the widget.
    off_x = _MINIMAP_PAD + (avail_w - bbox_w * scale) / 2
    off_y = _MINIMAP_PAD + (avail_h - bbox_h * scale) / 2

    win_color = _MINIMAP_WIN_COLORS.get(status, _MINIMAP_WIN_COLOR_DEFAULT)

    def _draw(
        _da: Gtk.DrawingArea,
        ctx: cairo.Context,
        _width: int,
        _height: int,
    ) -> None:
        # Helper: transform a layout rect to widget pixel coords.
        def _tx(lx: float, ly: float, lw: float, lh: float) -> tuple[float, float, float, float]:
            return (
                off_x + (lx - bbox_x1) * scale,
                off_y + (ly - bbox_y1) * scale,
                lw * scale,
                lh * scale,
            )

        # Draw monitor outlines: foreground color at low opacity.
        # Fetch the foreground from the widget's style context so it
        # adapts to light/dark themes automatically.
        style = _da.get_style_context()
        fg = style.get_color()
        ctx.set_source_rgba(fg.red, fg.green, fg.blue, 0.25)
        ctx.set_line_width(1)
        for mr in monitor_rects:
            mx, my, mw, mh = _tx(*mr)
            _rounded_rect(ctx, mx, my, mw, mh, _MINIMAP_CORNER_RADIUS)
            ctx.stroke()

        # Draw the session window rectangle (filled).
        if wr is not None:
            wx, wy, ww, wh = _tx(*wr)
            ctx.set_source_rgba(*win_color)
            # Clamp to drawing area bounds for safety.
            ctx.rectangle(
                max(wx, 0), max(wy, 0),
                min(ww, _MINIMAP_WIDTH), min(wh, _MINIMAP_HEIGHT),
            )
            ctx.fill()

    da.set_draw_func(_draw)
    return da
