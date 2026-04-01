"""Profile configuration schema and store for ClaudeOverview.

Profiles map to Claude Code config directories (e.g. ~/.claude-personal,
~/.claude-work) and store metadata like the associated GitHub username.

State files:
  ~/.betterclaude/config.json         -- global config (default profile, flags)
  ~/.betterclaude/profiles/<name>.json -- one file per profile
"""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import orjson

log = logging.getLogger(__name__)


BASE_DIR = Path.home() / ".betterclaude"
PROFILES_DIR = BASE_DIR / "profiles"
CONFIG_PATH = BASE_DIR / "config.json"
SHARED_DIR = BASE_DIR / "shared"


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class Profile:
    """A named profile pointing to a Claude Code config directory."""

    name: str                    # e.g. "personal", "work"
    claude_config_dir: str       # e.g. "/home/m/.claude-personal"
    gh_user: str | None = None   # e.g. "smm-h" -- used to resolve GH_TOKEN at launch

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "claude_config_dir": self.claude_config_dir,
            "gh_user": self.gh_user,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Profile:
        return cls(
            name=data.get("name", ""),
            claude_config_dir=data.get("claude_config_dir", ""),
            gh_user=data.get("gh_user"),
        )


@dataclass(slots=True)
class GlobalConfig:
    """Top-level config stored at ~/.betterclaude/config.json."""

    version: int = 1
    default_profile: str | None = None       # name of default profile
    default_flags: list[str] = field(default_factory=lambda: [
        "--strict-mcp-config",
        "--allow-dangerously-skip-permissions",
    ])

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "default_profile": self.default_profile,
            "default_flags": self.default_flags,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GlobalConfig:
        return cls(
            version=data.get("version", 1),
            default_profile=data.get("default_profile"),
            default_flags=data.get("default_flags", [
                "--strict-mcp-config",
                "--allow-dangerously-skip-permissions",
            ]),
        )


# ---------------------------------------------------------------------------
# Directory helpers
# ---------------------------------------------------------------------------


def ensure_profile_dirs() -> None:
    """Create profiles/ and shared/ dirs if missing."""
    PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    SHARED_DIR.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# Atomic write helper
# ---------------------------------------------------------------------------


def _atomic_write(path: Path, data: bytes) -> None:
    """Write *data* to *path* atomically.

    Creates a temp file in the same directory, writes + fsyncs, then renames.
    Same-directory rename is atomic on POSIX filesystems.
    """
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        os.write(fd, data)
        os.fsync(fd)
        os.close(fd)
        fd = -1  # prevent double-close if rename fails below
        os.rename(tmp_path, path)
    except BaseException:
        try:
            if fd >= 0:
                os.close(fd)
        except OSError:
            pass
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# Config CRUD
# ---------------------------------------------------------------------------


def read_config() -> GlobalConfig:
    """Read config.json, return defaults if missing."""
    try:
        raw = CONFIG_PATH.read_bytes()
        data = orjson.loads(raw)
        return GlobalConfig.from_dict(data)
    except FileNotFoundError:
        return GlobalConfig()
    except Exception:
        log.warning("Malformed config file, using defaults: %s", CONFIG_PATH, exc_info=True)
        return GlobalConfig()


def write_config(config: GlobalConfig) -> None:
    """Write config.json atomically."""
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    _atomic_write(CONFIG_PATH, orjson.dumps(config.to_dict(), option=orjson.OPT_INDENT_2))


# ---------------------------------------------------------------------------
# Profile CRUD
# ---------------------------------------------------------------------------


def read_profile(name: str) -> Profile | None:
    """Read a single profile by name. Returns None if not found."""
    path = PROFILES_DIR / f"{name}.json"
    try:
        raw = path.read_bytes()
        data = orjson.loads(raw)
        return Profile.from_dict(data)
    except FileNotFoundError:
        return None
    except Exception:
        log.warning("Malformed profile file, skipping: %s", path, exc_info=True)
        return None


def read_all_profiles() -> list[Profile]:
    """Read all profile JSON files from profiles/."""
    if not PROFILES_DIR.is_dir():
        return []

    profiles: list[Profile] = []
    for entry in PROFILES_DIR.glob("*.json"):
        try:
            raw = entry.read_bytes()
            data = orjson.loads(raw)
            profiles.append(Profile.from_dict(data))
        except Exception:
            log.warning("Malformed profile file, skipping: %s", entry, exc_info=True)
    return profiles


def write_profile(profile: Profile) -> None:
    """Write profile to profiles/<name>.json atomically."""
    ensure_profile_dirs()
    path = PROFILES_DIR / f"{profile.name}.json"
    _atomic_write(path, orjson.dumps(profile.to_dict(), option=orjson.OPT_INDENT_2))


def delete_profile(name: str) -> bool:
    """Delete profile file. Returns True if deleted, False if not found."""
    path = PROFILES_DIR / f"{name}.json"
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False


# ---------------------------------------------------------------------------
# Convenience helpers
# ---------------------------------------------------------------------------


def find_profile_by_config_dir(config_dir: str) -> Profile | None:
    """Find a profile whose claude_config_dir matches *config_dir*.

    Iterates all registered profiles and returns the first match,
    or None if no profile uses that directory.
    """
    for p in read_all_profiles():
        if p.claude_config_dir == config_dir:
            return p
    return None


def get_default_profile() -> Profile | None:
    """Read config, then load the default profile by name. Returns None if not configured."""
    config = read_config()
    if config.default_profile is None:
        return None
    return read_profile(config.default_profile)


def is_valid_claude_profile(path: Path) -> bool:
    """Check whether *path* looks like a real Claude config directory.

    A valid profile must contain at least one of: ``settings.json``,
    ``credentials.json``, ``.credentials.json``, a ``projects/`` dir,
    or a ``sessions/`` dir.
    """
    markers = (
        path / "settings.json",
        path / "credentials.json",
        path / ".credentials.json",
        path / "projects",
        path / "sessions",
    )
    return any(m.exists() for m in markers)


def scan_profiles() -> list[Profile]:
    """Return all known profiles: from the store first, then filesystem fallback.

    Filesystem fallback scans ``~/.claude`` and ``~/.claude-*`` directories,
    validates them with :func:`is_valid_claude_profile`, and returns ad-hoc
    :class:`Profile` objects (name derived from dir name, no ``gh_user``).

    Store profiles take priority -- if a config dir is already registered,
    it is skipped during the filesystem scan.
    """
    store_profiles = read_all_profiles()
    known_dirs: set[str] = {p.claude_config_dir for p in store_profiles}

    adhoc: list[Profile] = []
    home = Path.home()

    base = home / ".claude"
    if base.is_dir() and str(base) not in known_dirs and is_valid_claude_profile(base):
        adhoc.append(Profile(name=base.name.lstrip("."), claude_config_dir=str(base)))

    for d in sorted(home.glob(".claude-*")):
        # Skip .claude-common (shared internal dir, not a profile)
        if d.name == ".claude-common":
            continue
        if d.is_dir() and str(d) not in known_dirs and is_valid_claude_profile(d):
            adhoc.append(Profile(name=d.name.lstrip("."), claude_config_dir=str(d)))

    return store_profiles + adhoc


def resolve_gh_token(profile: Profile) -> str | None:
    """Run ``gh auth token --user <gh_user>`` and return the token, or None on failure.

    Returns None if profile has no gh_user set.
    """
    if profile.gh_user is None:
        return None
    try:
        result = subprocess.run(
            ["gh", "auth", "token", "--user", profile.gh_user],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            return result.stdout.strip() or None
        return None
    except Exception:
        log.warning("Failed to resolve GH token for user %s", profile.gh_user, exc_info=True)
        return None
