"""Machine-local workspace resolution. Never infer a workspace from a project file."""

import os
import re
import sys
from pathlib import Path

_ORIGIN_PATTERN = re.compile(
    r"https://(?:ampcode\.com|[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.ampcode\.app)"
)


def get_home() -> Path:
    """Return the cross-platform user data directory for AI Council."""
    override = os.environ.get("AI_COUNCIL_HOME")
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")
        return Path(base) / "AI-Council"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "ai-council"
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")
        return Path(base) / "AI-Council"
    base = os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")
    return Path(base) / "ai-council"


def validate_origin(value: str) -> str:
    """Normalize and validate an Amp workspace origin URL."""
    url = value.strip().lower().removesuffix("/")
    if not _ORIGIN_PATTERN.fullmatch(url):
        raise ValueError(
            "Enter https://ampcode.com or https://<workspace>.ampcode.app without a path or credentials."
        )
    return url


def current_origin() -> str:
    """Return the saved Amp workspace origin, or an empty string if unset or invalid."""
    origin_file = get_home() / "workspace.txt"
    try:
        return validate_origin(origin_file.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return ""


def get_runs_dir(origin: str | None = None) -> Path:
    """Return the runs directory for the given or current workspace origin."""
    resolved = current_origin() if origin is None else (validate_origin(origin) if origin else "")
    return get_home() / (resolved.removeprefix("https://") or "offline") / "runs"
