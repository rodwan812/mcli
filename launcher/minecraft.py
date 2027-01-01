"""Minecraft installation and launch logic built on minecraft-launcher-lib."""

from __future__ import annotations

import platform
import shutil
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

from minecraft_launcher_lib import install as mll_install
from minecraft_launcher_lib import mod_loader, vanilla_launcher
from minecraft_launcher_lib.command import get_minecraft_command
from minecraft_launcher_lib.exceptions import (
    ExternalProgramError,
    InvalidChecksum,
    UnsupportedVersion,
    VersionNotFound,
)

from . import APP_NAME, APP_VERSION
from .config import AppPaths, Settings, is_safe_version_name, offline_uuid
from .java import find_java_for_minecraft
from .platforms import is_android
from .versions import (
    derive_mc_from_neoforge,
    normalize_neoforge_version,
    parse_numeric_version,
    required_java_major,
    resolve_minecraft_version,
)

LOADER_NAMES: tuple[str, ...] = ("Vanilla", "Fabric", "Forge", "NeoForge", "Quilt")
_MOD_LOADER_IDS = {"Fabric": "fabric", "Forge": "forge", "NeoForge": "neoforge", "Quilt": "quilt"}
_NEOFORGE_MAVEN = "https://maven.neoforged.net/releases/net/neoforged/neoforge"
_NEOFORGE_LEGACY_1_20_1_MAVEN = "https://maven.neoforged.net/releases/net/neoforged/forge"


class LauncherError(Exception):
    """Base class for errors that should be shown directly in the TUI."""


class InstallError(LauncherError):
    pass


class LaunchError(LauncherError):
    pass


class JavaNotFoundError(LauncherError):
    def __init__(self, major: int) -> None:
        self.major = major
        super().__init__(f"Java {major} not found, please install it")


@dataclass(frozen=True)
class InstallRequest:
    loader: str
    minecraft_version: str | None = None
    loader_version: str | None = None


@dataclass(frozen=True)
class InstallResult:
    version_id: str
    loader: str
    loader_version: str | None
    minecraft_version: str
    instance_dir: Path
    location: str


@dataclass(frozen=True)
class LaunchPlan:
    version_id: str
    minecraft_version: str
    required_java: int
    java_path: Path
    command: tuple[str, ...]
    game_dir: Path

    @property
    def log_file(self) -> Path:
        return self.game_dir / "logs" / "launcher-game.log"


# ---------------------------------------------------------------------------
# Install form validation
# ---------------------------------------------------------------------------

def validate_mc_version(text: str) -> tuple[str | None, str | None]:
    value = text.strip()
    if not value:
        return None, "Enter a Minecraft version, for example 1.21.11."
    if not is_safe_version_name(value):
        return None, "Versions may only use letters, numbers, dots, dashes, underscores, and plus signs."
    return value, None


def validate_forge_version(minecraft_version: str, text: str) -> tuple[str | None, str | None]:
    value = text.strip()
    if not value:
        return None, "Enter a Forge version, for example 36.1.0."
    prefix = f"{minecraft_version}-"
    if value.lower().startswith(prefix.lower()):
        value = value[len(prefix):]
    if not is_safe_version_name(value):
        return None, "Forge versions may only use letters, numbers, dots, dashes, underscores, and plus signs."
    return value, None


def validate_neoforge_version(text: str) -> tuple[str | None, str | None]:
    if not text.strip():
        return None, "Enter a NeoForge version, for example 21.1.269."
    value = normalize_neoforge_version(text)
    if not is_safe_version_name(value) or derive_mc_from_neoforge(value) is None:
        return None, "Enter a valid NeoForge version, for example 21.1.269 or 26.4.1.9-beta."
    return value, None


def _is_modern_mc(minecraft_version: str) -> bool:
    parsed = parse_numeric_version(minecraft_version)
    return parsed is not None and parsed[0] >= 26


# ---------------------------------------------------------------------------
# Background job state shared between worker threads and the TUI
# ---------------------------------------------------------------------------

class JobState:
    """Thread-safe progress and result holder for one background operation."""

    def __init__(
        self,
        kind: str,
        title: str = "",
        subtitle: str = "",
        *,
        target: str = "",
        version_id: str = "",
    ) -> None:
        self.kind = kind
        self.title = title
        self.subtitle = subtitle
        self._lock = threading.RLock()
        self._status = "Preparing..."
        self._current_file = ""
        self._current = 0
        self._maximum = 0
        self._target = target
        self._version_id = version_id
        self._done = False
        self._result: Any = None
        self._error: str | None = None
        self.thread: threading.Thread | None = None

    def set_status(self, status: str) -> None:
        text = str(status).strip() or "Working..."
        current_file = ""
        if text.startswith("Download "):
            remainder = text[len("Download "):].strip()
            # Phase names like "Download Libraries" are not file names.
            if remainder and remainder not in {"Libraries", "Assets"}:
                current_file = remainder
        with self._lock:
            self._status = text
            self._current_file = current_file

    def set_max(self, maximum: int) -> None:
        try:
            value = int(maximum)
        except (TypeError, ValueError):
            value = 0
        with self._lock:
            self._maximum = max(0, value)
            self._current = 0

    def set_progress(self, current: int) -> None:
        try:
            value = int(current)
        except (TypeError, ValueError):
            value = 0
        with self._lock:
            self._current = max(0, value)

    def update_meta(self, *, target: str | None = None, version_id: str | None = None) -> None:
        with self._lock:
            if target is not None:
                self._target = target
            if version_id is not None:
                self._version_id = version_id

    def finish(self, *, result: Any = None, error: str | None = None) -> None:
        with self._lock:
            self._result = result
            self._error = error
            if error is not None:
                self._status = "Failed"
                self._current_file = ""
            self._done = True

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "kind": self.kind,
                "title": self.title,
                "subtitle": self.subtitle,
                "status": self._status,
                "current_file": self._current_file,
                "current": self._current,
                "maximum": self._maximum,
                "target": self._target,
                "version_id": self._version_id,
                "done": self._done,
                "result": self._result,
                "error": self._error,
            }


def start_background_job(
    kind: str,
    title: str,
    subtitle: str,
    work: Callable[[JobState], Any],
    *,
    target: str = "",
    version_id: str = "",
) -> JobState:
    """Run work(state) in a daemon thread and expose only thread-safe state."""

    state = JobState(kind, title, subtitle, target=target, version_id=version_id)

    def runner() -> None:
        try:
            result = work(state)
        except Exception as exc:  # noqa: BLE001 - every worker error becomes TUI text.
            state.finish(error=format_user_error(exc))
        else:
            state.finish(result=result)

    thread = threading.Thread(target=runner, daemon=True, name=f"mcli-{kind}")
    state.thread = thread
    thread.start()
    return state


def format_user_error(exc: Exception) -> str:
    if isinstance(exc, LauncherError):
        return str(exc)
    if isinstance(exc, VersionNotFound):
        return f"Minecraft version {exc.version} was not found."
    if isinstance(exc, UnsupportedVersion):
        return f"Version {exc.version} is not supported."
    if isinstance(exc, InvalidChecksum):
        return "A downloaded file failed its checksum check. Please try again."
    if isinstance(exc, subprocess.CalledProcessError):
        return f"Installer command failed with exit code {exc.returncode}."
    if isinstance(exc, urllib.error.HTTPError):
        return f"Download failed (HTTP {exc.code})."
    if isinstance(exc, urllib.error.URLError):
        return f"Network error: {exc.reason}."
    text = str(exc).strip() or type(exc).__name__
    if len(text) > 600:
        text = text[:597] + "..."
    if (type(exc).__module__ or "").startswith("requests"):
        return f"Network error: {text}"
    return f"{type(exc).__name__}: {text}"


# ---------------------------------------------------------------------------
# Installing
# ---------------------------------------------------------------------------

@contextmanager
def mll_platform_compat() -> Iterator[None]:
    """Let minecraft-launcher-lib run on Android/Termux by treating it as Linux.

    minecraft-launcher-lib 8.0 checks platform.system() against only Windows,
    Darwin, and Linux, so on Termux/Android (where Python reports "Android")
    every Linux library and native rule is rejected. During mll calls only, we
    present the 64-bit Linux platform. The bundled JVM runtime download is
    skipped on Android because launching always uses the Java found on the
    device and Mojang's Linux runtime is not usable on Android/ARM64 anyway.
    """
    if not is_android():
        yield
        return

    original_system = platform.system
    original_install_jvm_runtime = mll_install.install_jvm_runtime

    def skip_install_jvm_runtime(*_args: Any, **_kwargs: Any) -> None:
        return None

    platform.system = lambda: "Linux"
    mll_install.install_jvm_runtime = skip_install_jvm_runtime
    try:
        yield
    finally:
        mll_install.install_jvm_runtime = original_install_jvm_runtime
        platform.system = original_system

def _decode_output(data: Any) -> str:
    if isinstance(data, (bytes, bytearray)):
        return bytes(data).decode("utf-8", errors="replace")
    return str(data or "")


def _friendly_install_error(exc: Exception, loader: str) -> InstallError:
    if isinstance(exc, InstallError):
        return exc
    if isinstance(exc, VersionNotFound):
        return InstallError(f"Minecraft version {exc.version} was not found.")
    if isinstance(exc, UnsupportedVersion):
        return InstallError(f"Minecraft version {exc.version} is not supported by {loader}.")
    if isinstance(exc, InvalidChecksum):
        return InstallError("A downloaded file failed its checksum check. Please try installing again.")
    if isinstance(exc, subprocess.CalledProcessError):
        message = f"The {loader} installer failed with exit code {exc.returncode}. Check the Java installation and try again."
        tail = _tail_output(_decode_output(exc.stderr) + "\n" + _decode_output(exc.stdout))
        if tail:
            message += f" {tail}"
        return InstallError(message)
    if isinstance(exc, ExternalProgramError):
        message = f"The {loader} installer failed. Check the Java installation and try again."
        tail = _tail_output(_decode_output(exc.stderr) + "\n" + _decode_output(exc.stdout))
        if tail:
            message += f" {tail}"
        return InstallError(message)
    module = type(exc).__module__ or ""
    text = str(exc).strip() or type(exc).__name__
    if module.startswith("requests") or "Connection" in type(exc).__name__ or "Timeout" in type(exc).__name__:
        return InstallError(f"Network error during installation: {text[:500]}")
    return InstallError(f"Installation failed: {text[:500]}")


def _download_file(url: str, destination: Path) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            with destination.open("wb") as output:
                shutil.copyfileobj(response, output)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise InstallError("the installer was not found in the NeoForge Maven repository.") from exc
        raise InstallError(f"could not download the NeoForge installer (HTTP {exc.code}).") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise InstallError(f"could not download the NeoForge installer: {exc}") from exc


def _tail_output(text: str | None, max_lines: int = 3) -> str:
    if not text:
        return ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    tail = " | ".join(lines[-max_lines:])
    return tail[:500]


def _manual_neoforge_details(minecraft_version: str, neoforge_version: str) -> tuple[str, str, str]:
    """Return (version_id, installer_url, installer_filename) for manual installs.

    These are NeoForge releases that minecraft-launcher-lib 8.0's mod_loader
    facade cannot resolve itself: the 26.x+ versioning scheme and the early
    1.20.1 releases published under net.neoforged:forge.
    """
    if minecraft_version == "1.20.1":
        artifact_version = f"1.20.1-{neoforge_version}"
        filename = f"forge-{artifact_version}-installer.jar"
        version_id = f"1.20.1-forge-{neoforge_version}"
        url = f"{_NEOFORGE_LEGACY_1_20_1_MAVEN}/{artifact_version}/{filename}"
        return version_id, url, filename

    filename = f"neoforge-{neoforge_version}-installer.jar"
    version_id = f"neoforge-{neoforge_version}"
    url = f"{_NEOFORGE_MAVEN}/{neoforge_version}/{filename}"
    return version_id, url, filename


def _uses_manual_neoforge(minecraft_version: str) -> bool:
    return _is_modern_mc(minecraft_version) or minecraft_version == "1.20.1"


def _install_manual_neoforge(
    minecraft_version: str,
    neoforge_version: str,
    version_id: str,
    installer_url: str,
    installer_filename: str,
    instance_dir: Path,
    java_path: str,
    callback: dict[str, Callable[[Any], None]],
    state: JobState,
) -> None:
    """Install NeoForge versions not supported by minecraft-launcher-lib's facade.

    We still use minecraft-launcher-lib for the vanilla game and for the final
    library pass, and run the official NeoForge installer for the loader itself.
    """
    state.set_status("Installing Minecraft")
    callback["setMax"](0)
    mll_install.install_minecraft_version(minecraft_version, str(instance_dir), callback=callback)

    try:
        vanilla_launcher.ensure_vanilla_launcher_profiles_exists(str(instance_dir))
    except OSError as exc:
        raise InstallError(f"Could not prepare the instance folder: {exc}") from exc

    with tempfile.TemporaryDirectory(prefix="mcli-neoforge-") as temp_dir:
        installer = Path(temp_dir) / installer_filename
        callback["setMax"](0)
        callback["setStatus"](f"Download {installer.name}")
        try:
            _download_file(installer_url, installer)
        except InstallError as exc:
            raise InstallError(f"NeoForge {neoforge_version} could not be installed: {exc}") from exc

        callback["setStatus"]("Running NeoForge installer")
        try:
            process = subprocess.run(
                [java_path, "-jar", str(installer), "--install-client", str(instance_dir)],
                cwd=temp_dir,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=None,
                check=False,
            )
        except OSError as exc:
            raise InstallError(f"Could not run the NeoForge installer with Java: {exc}") from exc

        if process.returncode != 0:
            tail = _tail_output(process.stdout)
            message = f"The NeoForge installer failed with exit code {process.returncode}."
            if tail:
                message += f" {tail}"
            raise InstallError(message)

    version_json = instance_dir / "versions" / version_id / f"{version_id}.json"
    if not version_json.is_file():
        raise InstallError(
            "The NeoForge installer finished, but it did not create the expected version files."
        )

    # Install the libraries and files listed in the version JSON the installer
    # just generated (the same final step minecraft-launcher-lib performs).
    state.set_status("Installing NeoForge files")
    mll_install.install_minecraft_version(version_id, str(instance_dir), callback=callback)


def install_version(paths: AppPaths, request: InstallRequest, state: JobState) -> InstallResult:
    """Install the requested version into its own instances/<version_id>/ folder."""
    loader = request.loader
    if loader not in LOADER_NAMES:
        raise InstallError(f"Unknown loader: {loader}")

    state.set_status("Preparing installation")
    state.update_meta(target=_request_target(request), version_id="")

    module = None
    mc_version: str
    loader_version: str | None = None
    version_id: str
    neoforge_installer: tuple[str, str] | None = None

    if loader == "Vanilla":
        mc_version, error = validate_mc_version(request.minecraft_version or "")
        if error:
            raise InstallError(error)
        version_id = mc_version
    elif loader in ("Fabric", "Quilt"):
        mc_version, error = validate_mc_version(request.minecraft_version or "")
        if error:
            raise InstallError(error)
        module = mod_loader.get_mod_loader(_MOD_LOADER_IDS[loader])
        state.set_status(f"Fetching latest stable {loader} loader version")
        try:
            versions = module.get_loader_versions(mc_version, True)
        except Exception as exc:  # noqa: BLE001
            raise _friendly_install_error(exc, loader) from exc
        if not versions:
            raise InstallError(f"No stable {loader} loader version was found for Minecraft {mc_version}.")
        loader_version = versions[0]
        version_id = module.get_installed_version(mc_version, loader_version)
    elif loader == "Forge":
        mc_version, error = validate_mc_version(request.minecraft_version or "")
        if error:
            raise InstallError(error)
        loader_version, error = validate_forge_version(mc_version, request.loader_version or "")
        if error:
            raise InstallError(error)
        module = mod_loader.get_mod_loader("forge")
        state.set_status("Checking available Forge versions")
        try:
            available = module.get_loader_versions(mc_version, False)
        except Exception as exc:  # noqa: BLE001
            raise _friendly_install_error(exc, loader) from exc
        if loader_version not in available:
            raise InstallError(f"Forge {loader_version} is not available for Minecraft {mc_version}.")
        version_id = module.get_installed_version(mc_version, loader_version)
    else:  # NeoForge
        loader_version, error = validate_neoforge_version(request.loader_version or "")
        if error:
            raise InstallError(error)
        derived = derive_mc_from_neoforge(loader_version)
        if derived is None:
            raise InstallError("Could not derive the Minecraft version from that NeoForge version.")
        mc_version = derived
        version_id = f"neoforge-{loader_version}"
        if _uses_manual_neoforge(mc_version):
            version_id, installer_url, installer_filename = _manual_neoforge_details(
                mc_version, loader_version or ""
            )
            neoforge_installer = (installer_url, installer_filename)
        else:
            module = mod_loader.get_mod_loader("neoforge")
            state.set_status("Checking available NeoForge versions")
            try:
                available = module.get_loader_versions(mc_version, False)
            except Exception as exc:  # noqa: BLE001
                raise _friendly_install_error(exc, loader) from exc
            if loader_version not in available:
                raise InstallError(f"NeoForge {loader_version} is not available for Minecraft {mc_version}.")

    target = f"Minecraft {mc_version}" if loader == "Vanilla" else f"{loader} {loader_version} for Minecraft {mc_version}"
    state.update_meta(target=target, version_id=version_id)

    if not is_safe_version_name(version_id):
        raise InstallError("The installer returned an invalid version id.")

    java_path: str | None = None
    if loader != "Vanilla":
        try:
            required = required_java_major(mc_version)
        except ValueError as exc:
            raise InstallError(str(exc)) from exc
        state.set_status(f"Looking for Java {required}")
        java_install = find_java_for_minecraft(mc_version)
        if java_install is None:
            raise JavaNotFoundError(required)
        java_path = str(java_install.path)

    instance_dir = paths.instance_dir(version_id)
    created_new = not instance_dir.exists()
    callback: dict[str, Callable[[Any], None]] = {
        "setStatus": state.set_status,
        "setMax": state.set_max,
        "setProgress": state.set_progress,
    }

    try:
        if instance_dir.exists() and not instance_dir.is_dir():
            raise InstallError(f"Instance path is not a folder: {instance_dir.name}")
        instance_dir.mkdir(parents=True, exist_ok=True)

        with mll_platform_compat():
            if loader == "Vanilla":
                state.set_status("Installing Minecraft")
                mll_install.install_minecraft_version(mc_version, str(instance_dir), callback=callback)
            elif loader == "NeoForge" and neoforge_installer is not None:
                installer_url, installer_filename = neoforge_installer
                _install_manual_neoforge(
                    mc_version,
                    loader_version or "",
                    version_id,
                    installer_url,
                    installer_filename,
                    instance_dir,
                    java_path or "",
                    callback,
                    state,
                )
            else:
                assert module is not None
                module.install(
                    mc_version,
                    str(instance_dir),
                    loader_version=loader_version,
                    callback=callback,
                    java=java_path,
                )

        version_json = instance_dir / "versions" / version_id / f"{version_id}.json"
        if not version_json.is_file():
            raise InstallError("Installation finished, but the version files are missing. Please try again.")
    except Exception as exc:
        if created_new and instance_dir.is_dir():
            shutil.rmtree(instance_dir, ignore_errors=True)
        if isinstance(exc, LauncherError):
            raise
        raise _friendly_install_error(exc, loader) from exc

    state.set_status("Installation complete")
    state.update_meta(target=target, version_id=version_id)
    return InstallResult(
        version_id=version_id,
        loader=loader,
        loader_version=loader_version,
        minecraft_version=mc_version,
        instance_dir=instance_dir,
        location=instance_dir.relative_to(paths.base_dir).as_posix(),
    )


def _request_target(request: InstallRequest) -> str:
    loader = request.loader
    if loader == "NeoForge":
        normalized = normalize_neoforge_version(request.loader_version or "")
        derived = derive_mc_from_neoforge(normalized)
        return f"NeoForge {normalized} for Minecraft {derived}" if derived else "NeoForge"
    mc_version = (request.minecraft_version or "").strip()
    if loader == "Vanilla":
        return f"Minecraft {mc_version}" if mc_version else "Minecraft"
    if request.loader_version:
        return f"{loader} {request.loader_version} for Minecraft {mc_version}"
    return f"{loader} for Minecraft {mc_version}" if mc_version else loader


def scan_installed_versions(paths: AppPaths) -> list[str]:
    """List instance folders in instances/.

    Every safe folder name counts as an installed instance. Play performs the
    deeper version-file check and reports incomplete folders in the TUI.
    """
    versions: list[str] = []
    try:
        entries = list(paths.instances_dir.iterdir())
    except OSError:
        return versions
    for entry in entries:
        name = entry.name
        try:
            if entry.is_dir() and is_safe_version_name(name):
                versions.append(name)
        except OSError:
            continue
    versions.sort(key=str.casefold)
    return versions


# ---------------------------------------------------------------------------
# Launching
# ---------------------------------------------------------------------------

def prepare_launch(paths: AppPaths, settings: Settings, version_id: str, state: JobState | None = None) -> LaunchPlan:
    """Validate files and Java, then build an offline launch command."""
    state = state or JobState("play")
    if not version_id:
        raise LaunchError("No version selected. Open Settings to choose an installed version.")
    if not is_safe_version_name(version_id):
        raise LaunchError("The selected version name is invalid.")

    instance_dir = paths.instance_dir(version_id)
    version_json = instance_dir / "versions" / version_id / f"{version_id}.json"
    if not version_json.is_file():
        raise LaunchError(f"Selected version '{version_id}' is not installed. Install it or choose another version in Settings.")

    state.update_meta(target=f"Minecraft {version_id}", version_id=version_id)
    state.set_status("Reading version information")
    mc_version = resolve_minecraft_version(version_id, instance_dir)
    try:
        required_java = required_java_major(mc_version)
    except ValueError as exc:
        raise LaunchError(str(exc)) from exc

    state.set_status(f"Looking for Java {required_java}")
    java_install = find_java_for_minecraft(mc_version)
    if java_install is None:
        raise JavaNotFoundError(required_java)

    state.set_status("Building launch command")
    options: dict[str, Any] = {
        "username": settings.username,
        "uuid": offline_uuid(settings.username),
        "token": _generate_access_token(),
        "executablePath": str(java_install.path),
        "gameDirectory": str(instance_dir),
        "launcherName": APP_NAME,
        "launcherVersion": APP_VERSION,
        "jvmArguments": [f"-Xmx{settings.ram_mb}M"],
        "customResolution": True,
        "resolutionWidth": str(settings.resolution_width),
        "resolutionHeight": str(settings.resolution_height),
    }

    try:
        with mll_platform_compat():
            command = get_minecraft_command(version_id, str(instance_dir), options)
    except VersionNotFound as exc:
        raise LaunchError(f"Version files for '{version_id}' are missing or incomplete. Reinstall it.") from exc
    except Exception as exc:  # noqa: BLE001
        raise LaunchError(f"Could not build the launch command: {exc}") from exc

    # minecraft-launcher-lib has no fullscreen option; pass fullscreen and make
    # sure resolution arguments exist even if a version JSON omitted their rules.
    if "--width" not in command:
        command.extend(["--width", str(settings.resolution_width)])
    if "--height" not in command:
        command.extend(["--height", str(settings.resolution_height)])
    if settings.fullscreen and "--fullscreen" not in command:
        command.append("--fullscreen")

    return LaunchPlan(
        version_id=version_id,
        minecraft_version=mc_version,
        required_java=required_java,
        java_path=java_install.path,
        command=tuple(command),
        game_dir=instance_dir,
    )


def _generate_access_token() -> str:
    import secrets

    return secrets.token_hex(16)


def start_game(plan: LaunchPlan) -> tuple[subprocess.Popen[bytes], Path]:
    """Start Minecraft with its output redirected to the instance log file."""
    log_file = plan.log_file
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        with log_file.open("wb") as output:
            process = subprocess.Popen(
                list(plan.command),
                cwd=str(plan.game_dir),
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
            )
    except (OSError, ValueError) as exc:
        raise LaunchError(f"Could not start Minecraft: {exc}") from exc
    return process, log_file


def relative_to_base(path: Path, base_dir: Path) -> str:
    try:
        return path.relative_to(base_dir).as_posix()
    except ValueError:
        return str(path)


def describe_game_exit(return_code: int, plan: LaunchPlan, paths: AppPaths) -> tuple[str, str]:
    if return_code == 0:
        return "info", "Minecraft closed."
    log_name = relative_to_base(plan.log_file, paths.base_dir)
    return "error", f"Minecraft exited with code {return_code}. See {log_name}."


def run_game_hidden(plan: LaunchPlan, base_dir: Path) -> tuple[str, str]:
    """Run Minecraft while the TUI is closed; return the notice for the next TUI."""
    print(f"Launching {plan.version_id}. Close Minecraft to return to the launcher.", flush=True)
    try:
        process, _log_file = start_game(plan)
    except LaunchError as exc:
        return "error", str(exc)
    return_code = process.wait()
    if return_code == 0:
        return "info", "Minecraft closed. Launcher resumed."
    log_name = relative_to_base(plan.log_file, base_dir)
    return "error", f"Minecraft exited with code {return_code}. See {log_name}."
