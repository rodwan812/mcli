"""Entry point for MCLI Launcher.

Run with: python main.py
"""

from __future__ import annotations

import os
import platform
import sys
from pathlib import Path

SUPPORTED_SYSTEMS = {"Windows", "Linux", "Darwin", "Android"}


def get_base_dir() -> Path:
    """Return the per-user folder that holds settings.json and instances/.

    The same data folder is used whether running from source or from an
    installed PyInstaller build. Nothing is written next to the executable,
    to the current working directory, or to PyInstaller's temporary folder.
    """
    system = platform.system()
    if system == "Windows":
        appdata = os.environ.get("APPDATA", "").strip()
        root = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return root / "mcli"
    if system == "Darwin":
        return Path.home() / "Library" / "Application Support" / "mcli"
    return Path.home() / ".local" / "share" / "mcli"


def main() -> int:
    system = platform.system()
    if system not in SUPPORTED_SYSTEMS:
        print(
            "MCLI Launcher supports Windows, Linux, macOS, and Android/Termux "
            f"on x86, x64, and ARM64 (detected: {system or 'unknown'}).",
            file=sys.stderr,
        )
        return 1

    # Imported after the platform check so unsupported systems fail quickly and
    # do not need the TUI dependencies to be importable.
    from launcher.app import run_launcher

    try:
        return run_launcher(get_base_dir())
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
