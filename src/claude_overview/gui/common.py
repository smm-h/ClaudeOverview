"""Shared helpers and constants for the GTK4 GUI.

Consolidates utilities that were duplicated across app.py and detail_panel.py.
"""

from __future__ import annotations

from datetime import datetime, timezone

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gtk  # noqa: E402

from claude_overview.state.schema import EffectiveStatus  # noqa: E402

# Map EffectiveStatus to (icon_name, css_class).
_STATUS_STYLE: dict[EffectiveStatus, tuple[str, str]] = {
    EffectiveStatus.RUNNING: ("radio-symbolic", "success"),
    EffectiveStatus.PAUSED: ("radio-symbolic", "accent"),
    EffectiveStatus.STALE: ("radio-symbolic", "warning"),
    EffectiveStatus.ENDED: ("radio-symbolic", "dim-label"),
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
