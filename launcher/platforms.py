"""Platform helpers for desktop systems, ARM64 hosts, and Android/Termux."""

from __future__ import annotations

import os
import platform
import sys
from pathlib import Path


def is_termux() -> bool:
    """Return True when running inside Termux (including older Termux Pythons)."""
    if os.environ.get("TERMUX_VERSION", "").strip():
        return True
    for variable in ("PREFIX", "TERMUX_PREFIX"):
        value = os.environ.get(variable, "").strip().strip('"').replace("\\", "/").lower()
        if "com.termux" in value:
            return True
    try:
        if "com.termux" in str(Path(sys.prefix)).replace("\\", "/").lower():
            return True
    except OSError:
        pass
    return False


def is_android() -> bool:
    """Return True on Android/Termux, including Pythons that report Linux."""
    return platform.system() == "Android" or sys.platform.startswith("android") or is_termux()


def termux_prefixes() -> list[Path]:
    """Return existing-looking Termux installation prefixes to search."""
    prefixes: list[Path] = []
    seen: set[str] = set()

    def add(path: Path) -> None:
        key = str(path)
        if key not in seen:
            seen.add(key)
            prefixes.append(path)

    for variable in ("PREFIX", "TERMUX_PREFIX"):
        value = os.environ.get(variable, "").strip().strip('"')
        if value:
            add(Path(value))

    # On Termux, sys.prefix is usually /data/data/com.termux/files/usr even
    # when PREFIX was not exported to the Python process.
    try:
        prefix = Path(sys.prefix)
        if "com.termux" in str(prefix).replace("\\", "/").lower():
            add(prefix)
    except OSError:
        pass

    add(Path("/data/data/com.termux/files/usr"))
    return prefixes
