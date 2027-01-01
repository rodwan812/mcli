"""Cross-platform Java discovery and exact-version selection."""

from __future__ import annotations

import os
import platform
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .platforms import is_android, termux_prefixes
from .versions import required_java_major

_JAVA_VERSION_RE = re.compile(r'version\s+"([^"]+)"', re.IGNORECASE)

_WINDOWS_VENDORS = (
    "Java",
    "Oracle",
    "Eclipse Adoptium",
    "Eclipse Foundation",
    "Adoptium",
    "AdoptOpenJDK",
    "Microsoft",
    "Zulu",
    "Azul",
    "Azul Systems",
    "Amazon Corretto",
    "Corretto",
    "BellSoft",
    "Liberica",
    "Semeru",
    "IBM",
    "GraalVM",
    "SapMachine",
    "OpenJDK",
    "RedHat",
    "JetBrains",
)

_LINUX_VENDOR_ROOTS = (
    "/opt/java",
    "/opt/jdk",
    "/opt/jdks",
    "/opt/temurin",
    "/opt/adoptium",
    "/opt/eclipse",
    "/opt/microsoft",
    "/opt/zulu",
    "/opt/azul",
    "/opt/corretto",
    "/opt/amazon-corretto",
    "/opt/liberica",
    "/opt/bellsoft",
    "/opt/semeru",
    "/opt/ibm",
    "/opt/graalvm",
    "/opt/openjdk",
    "/opt/oracle",
    "/opt/jetbrains",
    "/opt/sapmachine",
)


@dataclass(frozen=True)
class JavaInstallation:
    path: Path
    version: str
    major: int
    is_64bit: bool = True


def java_executable_name() -> str:
    return "java.exe" if platform.system() == "Windows" else "java"


def parse_java_major(version: str) -> int | None:
    """Turn 1.8.0_431 into 8, and 21.0.5 / 25-ea into 21 / 25."""
    match = re.match(r"^(\d+)(?:\.(\d+))?", version.strip())
    if match is None:
        return None
    first = int(match.group(1))
    if first == 1 and match.group(2) is not None:
        return int(match.group(2))
    return first


def parse_java_version(output: str) -> tuple[str, int] | None:
    """Extract the version string and major version from java -version output."""
    match = _JAVA_VERSION_RE.search(output)
    if match is None:
        return None
    version = match.group(1).strip()
    major = parse_java_major(version)
    if major is None:
        return None
    return version, major


def get_java_installation(executable: str | Path) -> JavaInstallation | None:
    """Run <java> -version and return its details, or None if it is not usable."""
    java_path = Path(executable)
    try:
        if not java_path.is_file():
            return None
        result = subprocess.run(
            [str(java_path), "-version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    output = (result.stderr + b"\n" + result.stdout).decode("utf-8", errors="replace")
    parsed = parse_java_version(output)
    if parsed is None:
        return None
    version, major = parsed
    return JavaInstallation(
        path=java_path,
        version=version,
        major=major,
        is_64bit="64-bit" in output.lower(),
    )


def _safe_iterdir(directory: Path) -> list[Path]:
    try:
        if not directory.is_dir():
            return []
        return sorted(directory.iterdir(), key=lambda item: item.name.casefold())
    except OSError:
        return []


def _java_executables_in_root(root: Path, exe_name: str, max_depth: int = 5) -> list[Path]:
    """Bounded search for bin/<java> below a known Java installation root."""
    found: list[Path] = []
    direct = root / "bin" / exe_name
    try:
        if direct.is_file():
            found.append(direct)
    except OSError:
        pass

    queue: list[tuple[Path, int]] = [(root, 0)]
    while queue:
        current, depth = queue.pop(0)
        if depth >= max_depth:
            continue
        for child in _safe_iterdir(current):
            try:
                if not child.is_dir():
                    continue
            except OSError:
                continue
            executable = child / "bin" / exe_name
            try:
                if executable.is_file():
                    found.append(executable)
            except OSError:
                pass
            try:
                is_link = child.is_symlink()
            except OSError:
                is_link = True
            if depth + 1 < max_depth and not is_link:
                queue.append((child, depth + 1))
    return found


def _env_path(name: str) -> Path | None:
    value = os.environ.get(name, "").strip().strip('"')
    return Path(value) if value else None


def _add_unique_path(target: list[Path], seen: set[str], path: Path) -> None:
    try:
        key = str(path).casefold() if platform.system() == "Windows" else str(path)
    except OSError:
        key = str(path)
    if key not in seen:
        seen.add(key)
        target.append(path)


def _windows_search_roots() -> list[Path]:
    home = Path.home()
    roots: list[Path] = []
    program_dirs: list[Path] = []
    seen_dirs: set[str] = set()
    for variable in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        value = _env_path(variable)
        if value is not None:
            _add_unique_path(program_dirs, seen_dirs, value)
    if not program_dirs:
        program_dirs = [Path(r"C:\Program Files"), Path(r"C:\Program Files (x86)")]

    for base in program_dirs:
        for vendor in _WINDOWS_VENDORS:
            roots.append(base / vendor)

    local_app_data = _env_path("LOCALAPPDATA") or (home / "AppData" / "Local")
    programs = local_app_data / "Programs"
    for vendor in _WINDOWS_VENDORS:
        roots.append(programs / vendor)

    roots.extend(
        [
            home / ".jdks",
            home / ".sdkman" / "candidates" / "java",
            home / ".asdf" / "installs" / "java",
        ]
    )
    return roots


def _macos_search_roots() -> list[Path]:
    home = Path.home()
    roots = [
        Path("/Library/Java/JavaVirtualMachines"),
        home / "Library" / "Java" / "JavaVirtualMachines",
        Path("/System/Library/Java/JavaVirtualMachines"),
    ]
    for opt_root in (Path("/usr/local/opt"), Path("/opt/homebrew/opt")):
        for entry in _safe_iterdir(opt_root):
            if entry.name.lower().startswith("openjdk"):
                roots.append(entry)
    roots.extend(
        [
            home / ".sdkman" / "candidates" / "java",
            home / ".asdf" / "installs" / "java",
            home / ".jdks",
        ]
    )
    return roots


def _linux_search_roots() -> list[Path]:
    home = Path.home()
    roots = [
        Path("/usr/lib/jvm"),
        Path("/usr/lib32/jvm"),
        Path("/usr/lib64/jvm"),
        Path("/usr/java"),
        Path("/usr/local/java"),
        Path("/usr/local/lib/jvm"),
        Path("/usr/local/lib/jvms"),
    ]
    roots.extend(Path(item) for item in _LINUX_VENDOR_ROOTS)

    opt_root = Path("/opt")
    vendor_words = (
        "jdk",
        "java",
        "temurin",
        "adoptium",
        "zulu",
        "corretto",
        "liberica",
        "bellsoft",
        "microsoft",
        "graalvm",
        "semeru",
        "openjdk",
        "oracle",
        "sapmachine",
    )
    for entry in _safe_iterdir(opt_root):
        name = entry.name.lower()
        if any(word in name for word in vendor_words):
            roots.append(entry)

    roots.extend(
        [
            home / ".sdkman" / "candidates" / "java",
            home / ".asdf" / "installs" / "java",
            home / ".jdks",
        ]
    )
    return roots


def _termux_search_roots() -> list[Path]:
    """Java locations used by Termux packages and common user installs."""
    home = Path.home()
    roots: list[Path] = []
    for prefix in termux_prefixes():
        roots.extend(
            [
                prefix / "lib" / "jvm",
                prefix / "opt",
                prefix / "jdk",
                prefix / "java",
            ]
        )
        termux_home = prefix.parent / "home"
        try:
            if termux_home.is_dir():
                roots.extend(
                    [
                        termux_home / ".jdks",
                        termux_home / ".sdkman" / "candidates" / "java",
                        termux_home / ".asdf" / "installs" / "java",
                        termux_home / "java",
                    ]
                )
        except OSError:
            pass
    roots.extend(
        [
            home / ".jdks",
            home / ".sdkman" / "candidates" / "java",
            home / ".asdf" / "installs" / "java",
            home / "java",
        ]
    )
    return roots


def _platform_search_roots() -> list[Path]:
    system = platform.system()
    if system == "Windows":
        return _windows_search_roots()
    if system == "Darwin":
        return _macos_search_roots()

    # Android and Termux: look in Termux's prefix first, then also include
    # Linux locations so proot/Termux:X11 setups with a Linux rootfs work.
    if system == "Android" or is_android():
        roots = _termux_search_roots()
        roots.extend(_linux_search_roots())
        return roots
    if system == "Linux":
        return _linux_search_roots()
    return []


def candidate_java_paths() -> list[Path]:
    """Return ordered, de-duplicated candidate paths to java executables."""
    exe_name = java_executable_name()
    candidates: list[Path] = []
    seen: set[str] = set()
    is_windows = platform.system() == "Windows"

    def add(executable: Path) -> None:
        try:
            if not executable.is_file():
                return
            resolved = executable.resolve()
            key = str(resolved).casefold() if is_windows else str(resolved)
        except OSError:
            key = str(executable)
        if key not in seen:
            seen.add(key)
            candidates.append(executable)

    # Explicit environment variables first.
    for variable in ("JAVA_HOME", "JDK_HOME"):
        home = _env_path(variable)
        if home is not None:
            add(home / "bin" / exe_name)

    # Every Java entry on PATH, not just the first one.
    for part in os.environ.get("PATH", "").split(os.pathsep):
        part = part.strip().strip('"')
        if part:
            add(Path(part) / exe_name)

    # Common install locations per OS and vendor.
    for root in _platform_search_roots():
        for executable in _java_executables_in_root(root, exe_name):
            add(executable)

    return candidates


def discover_java_installations() -> list[JavaInstallation]:
    """Detect every usable Java by running it with -version."""
    installations: list[JavaInstallation] = []
    for candidate in candidate_java_paths():
        installation = get_java_installation(candidate)
        if installation is not None:
            installations.append(installation)
    return installations


def _host_prefers_64bit() -> bool:
    machine = platform.machine().lower()
    if machine in {"amd64", "x86_64", "x64", "arm64", "aarch64", "ppc64le", "s390x", "riscv64"}:
        return True
    try:
        return platform.architecture()[0] == "64bit"
    except OSError:
        return True


def find_java_for_minecraft(
    minecraft_version: str,
    installations: list[JavaInstallation] | None = None,
) -> JavaInstallation | None:
    """Return a Java with exactly the required major version, never a newer one."""
    required = required_java_major(minecraft_version)
    if installations is None:
        installations = discover_java_installations()

    matching = [item for item in installations if item.major == required]
    if not matching:
        return None

    prefer_64bit = _host_prefers_64bit()
    for item in matching:
        if item.is_64bit == prefer_64bit:
            return item
    return matching[0]
