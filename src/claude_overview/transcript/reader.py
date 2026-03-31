"""JSONL transcript reader -- loads and parses Claude session transcripts."""

from __future__ import annotations

import logging
from pathlib import Path

import msgspec
import orjson

log = logging.getLogger(__name__)


class MessageSummary(msgspec.Struct):
    """Partial parse of a JSONL line for list view -- only extracts needed fields."""

    type: str = ""
    uuid: str = ""
    timestamp: str | None = None
    message: dict | None = None  # Partially parsed, contains role/content


def resolve_transcript_path(
    session_id: str, known_path: str | None = None
) -> Path | None:
    """Find the JSONL transcript file for a session.

    First checks known_path (from state file). If not found, scans
    ~/.claude/projects/ and ~/.claude-*/projects/ for <session_id>.jsonl.
    """
    if known_path:
        p = Path(known_path).expanduser()
        if p.is_file():
            return p

    # Scan common profile directories for the transcript
    home = Path.home()
    for profile_dir in [home / ".claude"] + list(home.glob(".claude-*")):
        projects_dir = profile_dir / "projects"
        if not projects_dir.is_dir():
            continue
        try:
            entries = list(projects_dir.iterdir())
        except PermissionError:
            log.debug("Cannot list %s (permission denied), skipping", projects_dir)
            continue
        for project_dir in entries:
            try:
                if not project_dir.is_dir():
                    continue
                candidate = project_dir / f"{session_id}.jsonl"
                if candidate.is_file():
                    return candidate
            except PermissionError:
                log.debug("Cannot access %s (permission denied), skipping", project_dir)
                continue
    return None


class TranscriptReader:
    """Reads and parses a JSONL transcript file.

    Files under MAX_SIMPLE_LOAD are loaded in full. Larger files are
    tail-loaded (last MAX_SIMPLE_LOAD bytes) to avoid MemoryError.
    """

    MAX_SIMPLE_LOAD = 10 * 1024 * 1024  # 10MB

    def __init__(self, path: Path):
        self.path = path
        self._lines: list[bytes] = []
        self._summaries: dict[int, MessageSummary] = {}
        self._full_cache: dict[int, dict] = {}
        self._truncated = False
        self._skipped_bytes = 0

    def load(self) -> int:
        """Load the file. Returns the number of lines (messages).

        Returns 0 if the file has been deleted since the reader was created
        (TOCTOU race between path resolution and load).
        """
        # Reset truncation state so a re-load of a now-smaller file
        # does not carry stale "truncated" from a previous call.
        self._truncated = False
        self._skipped_bytes = 0

        try:
            size = self.path.stat().st_size
        except FileNotFoundError:
            log.warning("Transcript file disappeared: %s", self.path)
            return 0

        try:
            if size > self.MAX_SIMPLE_LOAD:
                # Tail-load: read only the last MAX_SIMPLE_LOAD bytes, then
                # discard the first partial line to avoid broken JSON.
                skip = size - self.MAX_SIMPLE_LOAD
                with open(self.path, "rb") as f:
                    f.seek(skip)
                    raw = f.read()
                # Drop partial first line.  If no newline exists in the
                # chunk the entire 10MB is a slice of one huge JSONL line
                # and contains no complete parseable records.
                nl = raw.find(b"\n")
                if nl != -1:
                    raw = raw[nl + 1 :]
                else:
                    raw = b""
                    log.warning(
                        "Tail-loaded chunk of %s has no newline -- "
                        "entire chunk is a partial JSONL line, "
                        "returning 0 messages",
                        self.path,
                    )
                self._truncated = True
                self._skipped_bytes = skip
                log.info(
                    "Tail-loaded %s (%dMB), skipped first %dMB",
                    self.path, size // (1024 * 1024), skip // (1024 * 1024),
                )
            else:
                raw = self.path.read_bytes()
        except FileNotFoundError:
            log.warning("Transcript file disappeared: %s", self.path)
            return 0

        self._lines = [line for line in raw.split(b"\n") if line.strip()]
        self._summaries.clear()
        self._full_cache.clear()
        return len(self._lines)

    @property
    def line_count(self) -> int:
        return len(self._lines)

    @property
    def truncated(self) -> bool:
        return self._truncated

    def get_summary(self, index: int) -> MessageSummary | None:
        """Get a partial parse of line at index. Uses msgspec for speed."""
        if index in self._summaries:
            return self._summaries[index]
        if not (0 <= index < len(self._lines)):
            return None
        try:
            summary = msgspec.json.decode(self._lines[index], type=MessageSummary)
            self._summaries[index] = summary
            # Evict old entries if cache grows too large
            if len(self._summaries) > 2000:
                keys = sorted(self._summaries.keys(), key=lambda k: abs(k - index))
                for k in keys[1000:]:
                    del self._summaries[k]
            return summary
        except Exception:
            log.debug("Failed to parse summary for line %d", index, exc_info=True)
            return None

    def get_full(self, index: int) -> dict | None:
        """Get full parse of line at index. Uses orjson for speed."""
        if index in self._full_cache:
            return self._full_cache[index]
        if not (0 <= index < len(self._lines)):
            return None
        try:
            data = orjson.loads(self._lines[index])
            self._full_cache[index] = data
            # Keep cache bounded (threshold=200, retention=100 to avoid
            # eviction on every single miss once the cache fills up)
            if len(self._full_cache) > 200:
                keys = sorted(
                    self._full_cache.keys(), key=lambda k: abs(k - index)
                )
                for k in keys[100:]:
                    del self._full_cache[k]
            return data
        except Exception:
            log.debug("Failed to parse full message for line %d", index, exc_info=True)
            return None
