"""Minecraft version parsing, mod loader version math, and Java requirements."""

from __future__ import annotations

import json
import re
from pathlib import Path

_NUMERIC_VERSION_RE = re.compile(r"^[vV]?(\d+)\.(\d+)(?:\.(\d+))?(?=$|[._+-])")
_VERSION_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9.])(\d+\.\d+(?:\.\d+)*)")


def parse_numeric_version(version: str) -> tuple[int, int, int] | None:
    """Turn strings like 1.21.11 or 26.4.1-rc-1 into a numeric triple."""
    match = _NUMERIC_VERSION_RE.match(version.strip())
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)


def required_java_major(minecraft_version: str) -> int:
    """Return the exact Java major version required by the launcher rules."""
    numbers = parse_numeric_version(minecraft_version)
    if numbers is None:
        raise ValueError(f"Cannot determine the Java version for Minecraft '{minecraft_version}'")

    major, minor, patch = numbers
    if major >= 26:
        return 25
    if major == 1:
        if (minor, patch) >= (20, 6):
            return 21
        if (minor, patch) >= (17, 0):
            return 17
        return 8
    raise ValueError(f"Cannot determine the Java version for Minecraft '{minecraft_version}'")


def normalize_neoforge_version(neoforge_version: str) -> str:
    """Strip optional prefixes from user-entered NeoForge versions."""
    raw = neoforge_version.strip()
    if raw.lower().startswith("neoforge-"):
        raw = raw[len("neoforge-"):]
    # Early NeoForge for 1.20.1 used Maven-style 1.20.1-47.1.x versions.
    if raw.startswith("1.20.1-"):
        raw = raw[len("1.20.1-"):]
    return raw


def derive_mc_from_neoforge(neoforge_version: str) -> str | None:
    """Derive the Minecraft version from a NeoForge version such as 21.1.269."""
    raw = normalize_neoforge_version(neoforge_version)

    core = re.split(r"[-+]", raw, maxsplit=1)[0]
    parts = core.split(".")
    if len(parts) < 3 or not all(part.isdigit() for part in parts):
        return None

    major, minor, patch = (int(part) for part in parts[:3])
    if major == 47:
        # NeoForge used Forge-style 47.x builds for Minecraft 1.20.1.
        return "1.20.1"
    if major >= 26:
        # 26.4.1.9-beta -> 26.4.1, 26.2.0.95 -> 26.2
        mc_parts = [str(major), str(minor), str(patch)]
        if patch == 0:
            mc_parts.pop()
        return ".".join(mc_parts)
    if 20 <= major <= 25:
        # 21.1.269 -> 1.21.1, 21.0.167 -> 1.21, 20.2.93 -> 1.20.2
        return f"1.{major}" if minor == 0 else f"1.{major}.{minor}"
    return None


def _is_minecraft_token(token: str) -> bool:
    major = int(token.split(".", 1)[0])
    return major == 1 or major >= 26


def extract_minecraft_version(version_id: str) -> str:
    """Extract the Minecraft version from vanilla and mod loader version ids."""
    vid = version_id.strip()
    if not vid:
        return vid

    lower = vid.lower()

    if lower.startswith("neoforge-"):
        derived = derive_mc_from_neoforge(vid[len("neoforge-"):])
        if derived is not None:
            return derived

    forge_marker = lower.find("-forge-")
    if forge_marker > 0:
        prefix = vid[:forge_marker]
        if re.fullmatch(r"\d+\.\d+(?:\.\d+)*", prefix):
            return prefix

    if lower.startswith("fabric-loader-") or lower.startswith("quilt-loader-"):
        prefix = "fabric-loader-" if lower.startswith("fabric-loader-") else "quilt-loader-"
        rest = vid[len(prefix):]
        # The Minecraft version comes after the loader version, so prefer the
        # last matching token (a future 1.x loader version must not win).
        for match in reversed(list(_VERSION_TOKEN_RE.finditer(rest))):
            token = match.group(1)
            if _is_minecraft_token(token):
                return token

    for match in _VERSION_TOKEN_RE.finditer(vid):
        token = match.group(1)
        if _is_minecraft_token(token):
            return token

    # Snapshot ids and custom names have no dotted release number; use as-is.
    return vid


def resolve_minecraft_version(version_id: str, instance_dir: str | Path | None = None) -> str:
    """Prefer the installed version JSON's inheritsFrom chain, with id parsing as fallback."""
    if instance_dir is None:
        return extract_minecraft_version(version_id)

    install_path = Path(instance_dir)
    current = version_id
    for _ in range(8):
        version_json = install_path / "versions" / current / f"{current}.json"
        try:
            data = json.loads(version_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return extract_minecraft_version(current)
        if not isinstance(data, dict):
            return extract_minecraft_version(current)
        parent = data.get("inheritsFrom")
        if isinstance(parent, str) and parent.strip():
            current = parent.strip()
            continue
        return extract_minecraft_version(current)
    return extract_minecraft_version(current)
