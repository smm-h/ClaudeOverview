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
    def get_monitors(self) -> list[dict]:
        """Return logical monitor info.

        Each dict has: x, y, width, height, scale, connector, primary.
        """
        ...

    @abc.abstractmethod
    def is_available(self) -> bool:
        """Return True if the compositor integration is functional."""
        ...
