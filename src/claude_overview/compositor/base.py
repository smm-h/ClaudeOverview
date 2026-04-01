"""Abstract base class for compositor adapters.

Defines the interface that compositor-specific implementations (GNOME, KDE, etc.)
must satisfy for window management operations (list, move, resize, focus) and
monitor introspection.
"""

from __future__ import annotations

import abc


class CompositorAdapter(abc.ABC):
    """Interface for interacting with the desktop compositor."""

    @abc.abstractmethod
    def list_windows(self) -> list[dict]:
        """Return list of window dicts with keys: id, pid, x, y, width, height, title, wm_class, focus."""
        ...

    @abc.abstractmethod
    def move_resize(self, window_id: int, x: int, y: int, w: int, h: int) -> None:
        """Move and resize a window."""
        ...

    @abc.abstractmethod
    def activate(self, window_id: int) -> None:
        """Focus and raise a window."""
        ...

    @abc.abstractmethod
    def close_window(self, window_id: int) -> None:
        """Request the compositor to close a window gracefully."""
        ...

    @abc.abstractmethod
    def get_monitors(self) -> list[dict]:
        """Return logical monitor info.

        Each dict has: x, y, width, height, scale, connector, primary.
        """
        ...

    @abc.abstractmethod
    def is_available(self) -> bool:
        """Return True if the compositor integration is functional."""
        ...

    def infer_monitor(self, x: int, y: int, width: int, height: int) -> dict | None:
        """Infer which monitor a window belongs to from its geometry.

        Algorithm:
          1. Compute overlap area between the window rect and each monitor.
             Return the monitor with the largest overlap.
          2. If no overlap with any monitor, return the primary monitor.
          3. If no primary, return the first monitor.
          4. If no monitors at all, return None.
        """
        monitors = self.get_monitors()
        if not monitors:
            return None

        # Find monitor with the largest overlap area.
        # Window coordinates from the claude-overview extension are in physical pixels,
        # while monitor rects from Mutter DisplayConfig are in logical pixels.
        # Normalize window coords to each monitor's logical space before comparing.
        best = None
        best_area = 0
        for m in monitors:
            scale = m.get("scale", 1.0)
            lx = x / scale
            ly = y / scale
            lw = width / scale
            lh = height / scale
            ox = max(lx, m["x"])
            oy = max(ly, m["y"])
            ox2 = min(lx + lw, m["x"] + m["width"])
            oy2 = min(ly + lh, m["y"] + m["height"])
            overlap = max(0, ox2 - ox) * max(0, oy2 - oy)
            if overlap > best_area:
                best_area = overlap
                best = m
        if best is not None:
            return best

        # No overlap -- fall back to primary monitor.
        for m in monitors:
            if m.get("primary"):
                return m

        return monitors[0]
