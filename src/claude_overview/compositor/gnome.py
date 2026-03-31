"""GNOME Wayland compositor adapter using dasbus.

Talks to two DBus interfaces:
  1. window-calls extension (org.gnome.Shell.Extensions.Windows) -- list, move,
     resize, and focus windows.
  2. Mutter DisplayConfig (org.gnome.Mutter.DisplayConfig) -- monitor layout.
"""

from __future__ import annotations

import json
import logging

from dasbus.connection import SessionMessageBus
from dasbus.error import DBusError
from gi.repository import GLib

from claude_overview.compositor.base import CompositorAdapter

log = logging.getLogger(__name__)


class GnomeCompositor(CompositorAdapter):
    """GNOME Wayland compositor adapter using the window-calls extension and Mutter."""

    def __init__(self) -> None:
        self._bus = SessionMessageBus()
        self._wc_proxy = None  # lazy init for window-calls extension
        self._display_proxy = None  # lazy init for Mutter DisplayConfig
        self._available: bool | None = None  # cached availability check

    # ------------------------------------------------------------------
    # Proxy helpers (lazy-initialized)
    # ------------------------------------------------------------------

    def _get_wc_proxy(self):
        """Get or create the window-calls extension DBus proxy."""
        if self._wc_proxy is None:
            self._wc_proxy = self._bus.get_proxy(
                "org.gnome.Shell",
                "/org/gnome/Shell/Extensions/Windows",
            )
        return self._wc_proxy

    def _get_display_proxy(self):
        """Get or create the Mutter DisplayConfig DBus proxy."""
        if self._display_proxy is None:
            self._display_proxy = self._bus.get_proxy(
                "org.gnome.Mutter.DisplayConfig",
                "/org/gnome/Mutter/DisplayConfig",
            )
        return self._display_proxy

    # ------------------------------------------------------------------
    # CompositorAdapter interface
    # ------------------------------------------------------------------

    def is_available(self) -> bool:
        if self._available is None:
            try:
                self._get_wc_proxy().List()
                self._available = True
            except (DBusError, GLib.Error, TimeoutError, AttributeError) as e:
                log.debug("Compositor not available: %s", e)
                self._available = False
        return self._available

    def list_windows(self) -> list[dict]:
        try:
            raw = self._get_wc_proxy().List()
            return json.loads(raw)
        except (DBusError, GLib.Error, TimeoutError, AttributeError, json.JSONDecodeError) as e:
            log.warning("Failed to list windows: %s", e)
            return []

    def move_resize(self, window_id: int, x: int, y: int, w: int, h: int) -> None:
        self._get_wc_proxy().MoveResize(window_id, x, y, w, h)

    def activate(self, window_id: int) -> None:
        self._get_wc_proxy().Activate(window_id)

    def get_monitors(self) -> list[dict]:
        """Parse Mutter's GetCurrentState() into a list of monitor dicts.

        GetCurrentState() returns a complex tuple:
          (serial, monitors, logical_monitors, properties)

        monitors (index 1): array of physical monitors, each:
          ((connector, vendor, product, serial), modes, properties)
        modes: array of (mode_id, width, height, refresh, preferred_scale,
                         supported_scales, properties)
          -- current mode has "is-current" in its properties dict.

        logical_monitors (index 2): array of logical monitors, each:
          (x, y, scale, transform, primary, assigned_monitors, properties)
        assigned_monitors: array of (connector, vendor, product, serial)
        """
        try:
            result = self._get_display_proxy().GetCurrentState()

            monitors_raw = result[1]  # physical monitors
            logical_raw = result[2]  # logical monitors

            # Build connector -> (mode_width, mode_height) map from physical monitors.
            # The current mode is identified by "is-current" in its properties dict.
            connector_modes: dict[str, tuple[int, int]] = {}
            for monitor in monitors_raw:
                ids = monitor[0]  # (connector, vendor, product, serial)
                connector = ids[0]
                modes = monitor[1]
                for mode in modes:
                    # mode properties are at index 6
                    props = mode[6] if len(mode) > 6 else {}
                    # dasbus may unpack Variant values; handle both dict and
                    # GLib.Variant-like objects.
                    is_current = False
                    if isinstance(props, dict):
                        is_current = bool(props.get("is-current"))
                    elif hasattr(props, "unpack"):
                        # Raw GLib.Variant -- unpack to dict first
                        unpacked = props.unpack()
                        if isinstance(unpacked, dict):
                            is_current = bool(unpacked.get("is-current"))
                    if is_current:
                        connector_modes[connector] = (mode[1], mode[2])
                        break

            result_monitors: list[dict] = []
            for lm in logical_raw:
                x, y, scale = lm[0], lm[1], lm[2]
                primary = lm[4]
                assigned = lm[5]  # array of (connector, vendor, product, serial)

                # Get connector name from first assigned monitor.
                connector = assigned[0][0] if assigned else "unknown"

                # Derive logical dimensions from physical mode + scale.
                phys = connector_modes.get(connector)
                if phys is None:
                    phys = (1920, 1080)
                    log.warning(
                        "No physical mode found for connector %r; "
                        "falling back to %dx%d -- window placement may be incorrect",
                        connector, phys[0], phys[1],
                    )
                logical_w = round(phys[0] / scale)
                logical_h = round(phys[1] / scale)

                result_monitors.append({
                    "x": x,
                    "y": y,
                    "width": logical_w,
                    "height": logical_h,
                    "scale": scale,
                    "connector": connector,
                    "primary": primary,
                })

            return result_monitors
        except (DBusError, GLib.Error, TimeoutError, AttributeError, KeyError, IndexError, TypeError) as exc:
            log.warning("Failed to get monitor info: %s", exc)
            return []

    # ------------------------------------------------------------------
    # Monitor inference
    # ------------------------------------------------------------------

    def infer_monitor(self, x: int, y: int, width: int, height: int) -> dict | None:
        """Infer which monitor a window belongs to from its geometry.

        Algorithm (replicates Mutter's internal logic):
          1. Compute window center point.
          2. Check which monitor rectangle contains the center.
          3. Fall back to largest overlap if center is outside all monitors.
          4. Fall back to primary monitor if no overlap at all.
        """
        monitors = self.get_monitors()
        if not monitors:
            return None

        cx = x + width / 2
        cy = y + height / 2

        # Check center-point containment.
        for m in monitors:
            if m["x"] <= cx < m["x"] + m["width"] and m["y"] <= cy < m["y"] + m["height"]:
                return m

        # Fall back: largest overlap area.
        best = None
        best_area = 0.0
        for m in monitors:
            ox = max(x, m["x"])
            oy = max(y, m["y"])
            ox2 = min(x + width, m["x"] + m["width"])
            oy2 = min(y + height, m["y"] + m["height"])
            overlap = max(0, ox2 - ox) * max(0, oy2 - oy)
            if overlap > best_area:
                best_area = overlap
                best = m
        if best:
            return best

        # Fall back: primary monitor.
        for m in monitors:
            if m.get("primary"):
                return m
        return monitors[0] if monitors else None
