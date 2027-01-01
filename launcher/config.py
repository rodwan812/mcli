"""Paths, settings persistence, and small validation helpers."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

# Limits used by both the settings screen and the settings file loader.
RAM_MIN_MB = 256
RAM_MAX_MB = 65536
WIDTH_MIN = 320
WIDTH_MAX = 16384
HEIGHT_MIN = 240
HEIGHT_MAX = 16384

USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{1,16}$")
# Version and loader names become folder names, so they must stay simple.
SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
NAME_MAX_LENGTH = 64

Notice = tuple[str, str]


def is_safe_version_name(value: str) -> bool:
    """Return True when a version or loader string is safe to use as a folder."""
    return bool(value) and len(value) <= NAME_MAX_LENGTH and bool(SAFE_NAME_RE.fullmatch(value))


def offline_uuid(username: str) -> str:
    """Build the same offline UUID as Java's UUID.nameUUIDFromBytes."""
    digest = hashlib.md5(f"OfflinePlayer:{username}".encode("utf-8")).digest()
    return str(uuid.UUID(bytes=digest, version=3))


@dataclass(frozen=True)
class AppPaths:
    """All writable files live next to main.py or next to the frozen executable."""

    base_dir: Path

    @property
    def settings_file(self) -> Path:
        return self.base_dir / "settings.json"

    @property
    def instances_dir(self) -> Path:
        return self.base_dir / "instances"

    def instance_dir(self, version_id: str) -> Path:
        return self.instances_dir / version_id

    def ensure(self) -> str | None:
        """Create the base and instances folders, returning an error text on failure."""
        try:
            self.base_dir.mkdir(parents=True, exist_ok=True)
            self.instances_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return f"Could not create the launcher folders: {exc}"
        return None


@dataclass(frozen=True)
class Settings:
    username: str = "Player"
    ram_mb: int = 2048
    resolution_width: int = 1280
    resolution_height: int = 720
    fullscreen: bool = False
    hide_on_launch: bool = True
    selected_version: str | None = None


def validate_username(text: str) -> tuple[str | None, str | None]:
    value = text.strip()
    if not USERNAME_RE.fullmatch(value):
        return None, "Username must be 1-16 characters using letters, numbers, or underscores."
    return value, None


def _is_ascii_digits(value: str) -> bool:
    return bool(value) and value.isascii() and value.isdigit()


def validate_ram(text: str) -> tuple[int | None, str | None]:
    value = text.strip()
    if not _is_ascii_digits(value):
        return None, "RAM must be a whole number of megabytes."
    amount = int(value)
    if not RAM_MIN_MB <= amount <= RAM_MAX_MB:
        return None, f"RAM must be between {RAM_MIN_MB} and {RAM_MAX_MB} MB."
    return amount, None


def validate_resolution(text: str, kind: str) -> tuple[int | None, str | None]:
    value = text.strip()
    label = "Width" if kind == "width" else "Height"
    minimum = WIDTH_MIN if kind == "width" else HEIGHT_MIN
    maximum = WIDTH_MAX if kind == "width" else HEIGHT_MAX
    if not _is_ascii_digits(value):
        return None, f"{label} must be a whole number of pixels."
    amount = int(value)
    if not minimum <= amount <= maximum:
        return None, f"{label} must be between {minimum} and {maximum} pixels."
    return amount, None


def _valid_int(value: Any, minimum: int, maximum: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and minimum <= value <= maximum


def _settings_from_dict(data: dict[str, Any]) -> tuple[Settings, list[str]]:
    """Validate every field separately so one bad value does not discard the rest."""
    defaults = Settings()
    issues: list[str] = []
    values: dict[str, Any] = {}

    raw_username = data.get("username", defaults.username)
    if isinstance(raw_username, str):
        username, error = validate_username(raw_username)
        if error:
            issues.append("username")
            username = defaults.username
        values["username"] = username
    else:
        issues.append("username")
        values["username"] = defaults.username

    int_fields = (
        ("ram_mb", RAM_MIN_MB, RAM_MAX_MB),
        ("resolution_width", WIDTH_MIN, WIDTH_MAX),
        ("resolution_height", HEIGHT_MIN, HEIGHT_MAX),
    )
    for key, minimum, maximum in int_fields:
        raw_value = data.get(key, getattr(defaults, key))
        if _valid_int(raw_value, minimum, maximum):
            values[key] = raw_value
        else:
            issues.append(key)
            values[key] = getattr(defaults, key)

    for key in ("fullscreen", "hide_on_launch"):
        raw_value = data.get(key, getattr(defaults, key))
        if isinstance(raw_value, bool):
            values[key] = raw_value
        else:
            issues.append(key)
            values[key] = getattr(defaults, key)

    raw_selected = data.get("selected_version", defaults.selected_version)
    if raw_selected is None:
        values["selected_version"] = None
    elif isinstance(raw_selected, str):
        candidate = raw_selected.strip()
        if not candidate:
            values["selected_version"] = None
        elif is_safe_version_name(candidate):
            values["selected_version"] = candidate
        else:
            issues.append("selected_version")
            values["selected_version"] = None
    else:
        issues.append("selected_version")
        values["selected_version"] = None

    return Settings(**values), issues


class SettingsStore:
    """Loads and atomically saves settings.json in the base folder."""

    def __init__(self, paths: AppPaths) -> None:
        self.paths = paths
        self.settings = Settings()

    def save(self, settings: Settings) -> str | None:
        """Write settings.json; returns an error message instead of raising."""
        target = self.paths.settings_file
        temp = target.with_name(target.name + ".tmp")
        try:
            self.paths.base_dir.mkdir(parents=True, exist_ok=True)
            temp.write_text(json.dumps(asdict(settings), indent=2) + "\n", encoding="utf-8")
            temp.replace(target)
        except OSError as exc:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
            return f"Could not save settings.json: {exc}"
        self.settings = settings
        return None

    def load(self) -> tuple[Settings, Notice | None]:
        """Load settings, repairing a missing or corrupted file without crashing."""
        warnings: list[str] = []
        folder_error = self.paths.ensure()
        if folder_error:
            warnings.append(folder_error)

        target = self.paths.settings_file
        if not target.exists():
            defaults = Settings()
            save_error = self.save(defaults)
            if save_error:
                warnings.append(save_error)
            return self.settings, ("error", " ".join(warnings)) if warnings else None

        try:
            raw_text = target.read_text(encoding="utf-8")
            raw_data = json.loads(raw_text)
            if not isinstance(raw_data, dict):
                raise ValueError("settings.json must contain a JSON object")
        except (OSError, ValueError) as exc:
            backup = target.with_name(target.name + ".bak")
            backup_note = ""
            if target.is_file():
                try:
                    target.replace(backup)
                    backup_note = " The invalid file was kept as settings.json.bak."
                except OSError:
                    backup_note = " The invalid file could not be backed up."
            defaults = Settings()
            save_error = self.save(defaults)
            message = f"settings.json was corrupted ({exc}); defaults were restored.{backup_note}"
            if save_error:
                message += f" {save_error}"
            return self.settings, ("error", message)

        settings, issues = _settings_from_dict(raw_data)
        self.settings = settings
        if issues:
            save_error = self.save(settings)
            message = "Some settings were invalid and were reset: " + ", ".join(issues) + "."
            if save_error:
                message += f" {save_error}"
            return self.settings, ("error", message)
        return self.settings, ("error", " ".join(warnings)) if warnings else None

    def update(self, **changes: Any) -> tuple[bool, str | None]:
        """Save a changed copy of the current settings; nothing changes on failure."""
        candidate = replace(self.settings, **changes)
        error = self.save(candidate)
        return error is None, error
