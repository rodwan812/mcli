"""Textual TUI for MCLI Launcher."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from rich.markup import escape
from textual import events
from textual.app import App, ComposeResult
from textual.containers import Vertical
from textual.widgets import Static

from .config import (
    AppPaths,
    Notice,
    Settings,
    SettingsStore,
    offline_uuid,
    validate_ram,
    validate_resolution,
    validate_username,
)
from .minecraft import (
    LOADER_NAMES,
    InstallRequest,
    InstallResult,
    JobState,
    LaunchError,
    LaunchPlan,
    describe_game_exit,
    install_version,
    prepare_launch,
    run_game_hidden,
    scan_installed_versions,
    start_background_job,
    start_game,
    validate_forge_version,
    validate_mc_version,
    validate_neoforge_version,
)
from .versions import derive_mc_from_neoforge

# The only colours used anywhere in the TUI.
BLACK = "#000000"
WHITE = "#ffffff"
GRAY = "#8a8a8a"

MAIN_MENU = ("Play", "Install", "Settings", "Exit")
SETTINGS_FIELDS = (
    ("username", "Username"),
    ("ram_mb", "RAM (MB)"),
    ("width", "Resolution width"),
    ("height", "Resolution height"),
    ("fullscreen", "Fullscreen"),
    ("hide_on_launch", "Hide launcher"),
    ("selected_version", "Selected version"),
)
TEXT_SETTING_KEYS = ("username", "ram_mb", "width", "height")
TOGGLE_SETTING_KEYS = ("fullscreen", "hide_on_launch")
_EDIT_LIMITS = {"username": 16, "ram_mb": 5, "width": 5, "height": 5}

PAGE_MAIN = "main"
PAGE_LOADER = "loader"
PAGE_FORM = "form"
PAGE_INSTALL_PROGRESS = "install_progress"
PAGE_INSTALL_RESULT = "install_result"
PAGE_PLAY_PROGRESS = "play_progress"
PAGE_SETTINGS = "settings"
PAGE_VERSION_PICKER = "version_picker"


class EditBuffer:
    """Small keyboard-only text buffer with a cursor and select-all-on-entry."""

    def __init__(self, text: str = "", *, select_all: bool = False) -> None:
        self.text = text
        self.cursor = len(text)
        self.select_all = select_all

    def insert(self, char: str, max_length: int) -> None:
        if self.select_all:
            self.text = char[:max_length]
            self.cursor = len(self.text)
            self.select_all = False
            return
        if len(self.text) >= max_length:
            return
        self.text = self.text[:self.cursor] + char + self.text[self.cursor:]
        self.cursor += 1

    def _clear(self) -> None:
        self.text = ""
        self.cursor = 0
        self.select_all = False

    def backspace(self) -> None:
        if self.select_all:
            self._clear()
            return
        if self.cursor > 0:
            self.text = self.text[:self.cursor - 1] + self.text[self.cursor:]
            self.cursor -= 1

    def delete(self) -> None:
        if self.select_all:
            self._clear()
            return
        if self.cursor < len(self.text):
            self.text = self.text[:self.cursor] + self.text[self.cursor + 1:]

    def move_left(self) -> None:
        if self.select_all:
            self.cursor = 0
            self.select_all = False
        else:
            self.cursor = max(0, self.cursor - 1)

    def move_right(self) -> None:
        if self.select_all:
            self.cursor = len(self.text)
            self.select_all = False
        else:
            self.cursor = min(len(self.text), self.cursor + 1)

    def move_home(self) -> None:
        self.cursor = 0
        self.select_all = False

    def move_end(self) -> None:
        self.cursor = len(self.text)
        self.select_all = False

    def select_end(self) -> None:
        self.select_all = True
        self.cursor = len(self.text)


def _edit_markup(edit: EditBuffer, *, show_marker: bool = True) -> str:
    """Render an edit buffer using only palette colours."""
    marker = f"[bold {GRAY}]› [/]" if show_marker else ""
    if edit.select_all and edit.text:
        return f"{marker}[bold {BLACK} on {GRAY}] {escape(edit.text)} [/]"
    before = escape(edit.text[:edit.cursor])
    after = escape(edit.text[edit.cursor:])
    cursor = f"[bold {WHITE}]▏[/]"
    return f"{marker}[bold {WHITE}]{before}[/]{cursor}[{WHITE}]{after}[/]"


def _event_char(event: events.Key) -> str | None:
    char = event.character
    if event.key == "space" and not char:
        char = " "
    if char and len(char) == 1 and char.isprintable():
        return char
    return None


class LauncherApp(App[LaunchPlan | None]):
    """Full-screen keyboard-only launcher UI."""

    TITLE = "MCLI Launcher"
    ENABLE_COMMAND_PALETTE = False

    CSS = """
    Screen {
        layout: vertical;
        align: center top;
        background: #000000;
        color: #ffffff;
    }
    #shell {
        width: 100%;
        max-width: 108;
        height: 100%;
        layout: vertical;
        padding: 1 2 0 2;
        background: #000000;
    }
    #header {
        height: auto;
        padding: 0 1;
        margin-bottom: 1;
        background: #000000;
    }
    #body {
        height: 1fr;
        padding: 1 2;
        background: #000000;
        color: #ffffff;
        border: round #8a8a8a;
    }
    #footer {
        height: auto;
        padding: 1 1 0 1;
        background: #000000;
    }
    """

    def __init__(self, paths: AppPaths, store: SettingsStore, notice: Notice | None = None) -> None:
        super().__init__()
        self.paths = paths
        self.store = store
        self.settings: Settings = store.settings
        self.main_notice: Notice | None = notice

        self.page = PAGE_MAIN
        self.menu_index = 0
        self.loader_index = 0

        self.form_loader = ""
        self.form_fields: list[tuple[str, str, str]] = []
        self.form_index = 0
        self.form_buffers: dict[str, str] = {}
        self.form_edit: EditBuffer | None = None
        self.form_error: str | None = None

        self.job: JobState | None = None
        self.install_request: InstallRequest | None = None
        self.install_result: InstallResult | None = None
        self.install_error: str | None = None
        self.install_warning: str | None = None
        self.play_version = ""

        self.game_process: Any = None
        self.game_plan: LaunchPlan | None = None

        self.settings_index = 0
        self.setting_edit: EditBuffer | None = None
        self.settings_error: str | None = None
        self.picker_versions: list[str] = []
        self.picker_index = 0

    # ------------------------------------------------------------------ layout

    def compose(self) -> ComposeResult:
        with Vertical(id="shell"):
            yield Static("", id="header", markup=True)
            yield Static("", id="body", markup=True)
            yield Static("", id="footer", markup=True)

    def on_mount(self) -> None:
        self._refresh()
        self.set_interval(0.1, self._tick)

    def on_resize(self, event: events.Resize) -> None:
        # Keep the responsive menu descriptions in sync with the terminal.
        self._refresh()

    def _refresh(self) -> None:
        self.query_one("#header", Static).update(self._render_header())
        self.query_one("#body", Static).update(self._render_body())
        self.query_one("#footer", Static).update(self._render_footer())

    def _render_header(self) -> str:
        selected = self.settings.selected_version
        if selected:
            shown = selected if len(selected) <= 34 else selected[:33] + "…"
            version = f"[{GRAY}]selected[/] [{WHITE}]{escape(shown)}[/]"
        else:
            version = f"[{GRAY}]selected[/] [{GRAY}]none[/]"
        return (
            f"[bold {WHITE}]◆ MCLI[/] [{GRAY}]launcher[/]"
            f"   [{GRAY}]·[/]   [{GRAY}]offline minecraft[/]"
            f"   [{GRAY}]·[/]   {version}"
        )

    def _render_body(self) -> str:
        if self.page == PAGE_MAIN:
            return self._body_main()
        if self.page == PAGE_LOADER:
            return self._body_loader()
        if self.page == PAGE_FORM:
            return self._body_form()
        if self.page == PAGE_INSTALL_PROGRESS:
            return self._body_install_progress()
        if self.page == PAGE_INSTALL_RESULT:
            return self._body_install_result()
        if self.page == PAGE_PLAY_PROGRESS:
            return self._body_play_progress()
        if self.page == PAGE_SETTINGS:
            return self._body_settings()
        if self.page == PAGE_VERSION_PICKER:
            return self._body_version_picker()
        return ""

    def _render_footer(self) -> str:
        if self.page == PAGE_MAIN:
            return self._hints(("↑↓", "Navigate"), ("Enter", "Select"), ("Q", "Quit"))
        if self.page == PAGE_LOADER:
            return self._hints(("↑↓", "Select"), ("Enter", "Confirm"), ("Esc", "Back"), ("Q", "Quit"))
        if self.page == PAGE_FORM:
            return self._hints(("Type", "Edit"), ("↑↓", "Field"), ("Enter", "Next / Install"), ("Esc", "Back"))
        if self.page == PAGE_INSTALL_PROGRESS:
            return (
                f"[{GRAY}]Installing in the background - please wait[/]   "
                f"[bold {BLACK} on {GRAY}] Q [/] [{GRAY}]Quit[/]"
            )
        if self.page == PAGE_INSTALL_RESULT:
            return self._hints(("Enter", "Menu"), ("Esc", "Menu"), ("Q", "Quit"))
        if self.page == PAGE_PLAY_PROGRESS:
            return (
                f"[{GRAY}]Preparing Minecraft - please wait[/]   "
                f"[bold {BLACK} on {GRAY}] Q [/] [{GRAY}]Quit[/]"
            )
        if self.page == PAGE_SETTINGS:
            if self.setting_edit is not None:
                return self._hints(
                    ("←→", "Move"),
                    ("Backspace", "Delete"),
                    ("Enter", "Save"),
                    ("Esc", "Cancel"),
                )
            return self._hints(("↑↓", "Navigate"), ("Enter", "Edit / Toggle"), ("Esc", "Back"), ("Q", "Quit"))
        if self.page == PAGE_VERSION_PICKER:
            return self._hints(("↑↓", "Select"), ("Enter", "Choose"), ("Esc", "Back"), ("Q", "Quit"))
        return ""

    def _hints(self, *pairs: tuple[str, str]) -> str:
        return "  ".join(
            f"[bold {BLACK} on {GRAY}] {escape(key)} [/] [{GRAY}]{escape(label)}[/]"
            for key, label in pairs
        )

    def _notice_markup(self, notice: Notice) -> str:
        kind, text = notice
        if kind == "error":
            return f"[bold {BLACK} on {GRAY}] ! [/] [bold {WHITE}]{escape(text)}[/]"
        return f"[bold {BLACK} on {GRAY}] i [/] [{WHITE}]{escape(text)}[/]"

    @staticmethod
    def _kv(label: str, value: str, *, value_style: str = WHITE, width: int = 13) -> str:
        return f"[{GRAY}]{escape(label):<{width}}[/]  [{value_style}]{escape(value)}[/]"

    def _wide(self) -> bool:
        # Descriptions are a nice touch on normal terminals but are hidden on
        # narrow phone screens so each row stays on one line.
        size = getattr(self, "size", None)
        if size is None:
            return True
        return size.width >= 76

    def _menu_item(self, label: str, description: str, selected: bool, width: int = 9) -> str:
        if selected:
            row = f"[bold {BLACK} on {GRAY}] › {escape(label):<{width}} [/]"
            if self._wide():
                return f"{row} [bold {WHITE}]{escape(description)}[/]"
            return row
        row = f"   [{WHITE}]{escape(label):<{width}}[/]"
        if self._wide():
            return f"{row} [{GRAY}]{escape(description)}[/]"
        return row

    def _body_main(self) -> str:
        lines = [
            f"[bold {GRAY}]MAIN MENU[/]",
            "",
            f"[bold {WHITE}]Minecraft, without the noise.[/]",
            f"[{GRAY}]Offline launcher for the terminal.[/]",
            "",
        ]
        descriptions = {
            "Play": "Launch the selected version",
            "Install": "Install a version or mod loader",
            "Settings": "Account, memory, display and Java",
            "Exit": "Close MCLI Launcher",
        }
        for index, item in enumerate(MAIN_MENU):
            lines.append(self._menu_item(item, descriptions[item], index == self.menu_index))
        if self.main_notice is not None:
            lines.extend(["", self._notice_markup(self.main_notice)])
        return "\n".join(lines)

    def _body_loader(self) -> str:
        lines = [
            f"[bold {GRAY}]INSTALL[/]",
            "",
            f"[bold {WHITE}]Choose a loader[/]",
            f"[{GRAY}]Pick what you want to install.[/]",
            "",
        ]
        descriptions = {
            "Vanilla": "Pure Minecraft, no mod loader",
            "Fabric": "Lightweight, fast mod loader",
            "Forge": "Classic Forge mod loader",
            "NeoForge": "Community fork of Forge",
            "Quilt": "Modern lightweight mod loader",
        }
        for index, loader in enumerate(LOADER_NAMES):
            lines.append(self._menu_item(loader, descriptions[loader], index == self.loader_index))
        return "\n".join(lines)

    def _form_fields_for(self, loader: str) -> list[tuple[str, str, str]]:
        if loader == "Forge":
            return [
                ("minecraft", "Minecraft version", "e.g. 1.16.5"),
                ("loader", "Forge version", "e.g. 36.1.0"),
            ]
        if loader == "NeoForge":
            return [("loader", "NeoForge version", "e.g. 21.1.269")]
        return [("minecraft", "Minecraft version", "e.g. 1.21.11")]

    def _body_form(self) -> str:
        lines = [
            f"[bold {GRAY}]INSTALL[/] [{GRAY}]/[/] [{WHITE}]{escape(self.form_loader)}[/]",
            "",
            f"[bold {WHITE}]Configure {escape(self.form_loader)}[/]",
            "",
        ]
        for index, (key, label, placeholder) in enumerate(self.form_fields):
            selected = index == self.form_index
            hint = f"  [{GRAY}]{escape(placeholder)}[/]" if placeholder else ""
            if selected:
                lines.append(f"[bold {BLACK} on {GRAY}] › {escape(label)} [/]{hint}")
                if self.form_edit is not None:
                    lines.append(f"  [{GRAY}]│[/] " + _edit_markup(self.form_edit, show_marker=False))
                else:
                    value = self.form_buffers.get(key, "")
                    lines.append(f"  [{GRAY}]│[/] [{WHITE}]{escape(value) if value else '—'}[/]")
            else:
                lines.append(f"  [{GRAY}]{escape(label)}[/]{hint}")
                value = self.form_buffers.get(key, "")
                if value:
                    lines.append(f"  [{GRAY}]│[/] [{WHITE}]{escape(value)}[/]")
            if index < len(self.form_fields) - 1:
                lines.append("")

        if self.form_loader in ("Fabric", "Quilt"):
            lines.extend(
                ["", f"[{GRAY}]The latest stable {self.form_loader} loader version is fetched automatically.[/]"]
            )
        elif self.form_loader == "NeoForge":
            raw = self.form_buffers.get("loader", "").strip()
            derived = derive_mc_from_neoforge(raw) if raw else None
            lines.append("")
            if derived is not None:
                lines.append(
                    f"[{GRAY}]Minecraft version[/]  [bold {WHITE}]{escape(derived)}[/] [{GRAY}](derived)[/]"
                )
            else:
                lines.append(f"[{GRAY}]Minecraft version is derived from the NeoForge version.[/]")

        if self.form_error:
            lines.extend(["", self._notice_markup(("error", self.form_error))])
        return "\n".join(lines)

    @staticmethod
    def _progress_parts(current: int, maximum: int, width: int = 40) -> tuple[str, int]:
        if maximum > 0:
            fraction = max(0.0, min(1.0, current / maximum))
        else:
            fraction = 0.0
        filled = int(round(fraction * width))
        if fraction > 0 and filled == 0:
            filled = 1
        percent = int(round(fraction * 100))
        return "█" * filled + "░" * (width - filled), percent

    def _body_install_progress(self) -> str:
        snap: dict[str, Any] = self.job.snapshot() if self.job is not None else {}
        loader = self.install_request.loader if self.install_request is not None else ""
        lines = [
            f"[bold {GRAY}]INSTALLING[/]" + (f" [{GRAY}]/ {escape(loader)}[/]" if loader else ""),
            "",
        ]
        target = str(snap.get("target") or "Preparing...")
        version_id = str(snap.get("version_id") or "Resolving...")
        status = str(snap.get("status") or "Preparing...")
        current_file = str(snap.get("current_file") or "-")
        current = int(snap.get("current") or 0)
        maximum = int(snap.get("maximum") or 0)

        lines.append(self._kv("Target", target, value_style=f"bold {WHITE}"))
        lines.append(self._kv("Version ID", version_id, value_style=WHITE if snap.get("version_id") else GRAY))
        lines.append("")
        lines.append(self._kv("Status", status))
        lines.append(self._kv("Current file", current_file))
        lines.append("")

        bar, percent = self._progress_parts(current, maximum)
        lines.append(f"[bold {WHITE}]{percent:>3}%[/]  [{GRAY}]{bar}[/]")
        if maximum > 0:
            lines.append(f"[{GRAY}]{current} / {maximum}[/]")
        return "\n".join(lines)

    def _body_play_progress(self) -> str:
        snap: dict[str, Any] = self.job.snapshot() if self.job is not None else {}
        status = str(snap.get("status") or "Preparing...")
        lines = [
            f"[bold {GRAY}]LAUNCHING[/]",
            "",
            self._kv("Version", self.play_version, value_style=f"bold {WHITE}"),
            self._kv("Status", status),
            "",
            f"[{GRAY}]Minecraft starts as soon as Java and the launch command are ready.[/]",
        ]
        return "\n".join(lines)

    @staticmethod
    def _result_target(result: InstallResult) -> str:
        if result.loader == "Vanilla" or not result.loader_version:
            return f"Minecraft {result.minecraft_version}"
        return f"{result.loader} {result.loader_version} for Minecraft {result.minecraft_version}"

    def _body_install_result(self) -> str:
        if self.install_error or self.install_result is None:
            lines = [
                f"[bold {GRAY}]INSTALL FAILED[/]",
                "",
                self._notice_markup(("error", self.install_error or "Installation failed for an unknown reason.")),
                "",
                f"[{GRAY}]Nothing was selected. Press Enter to return to the menu.[/]",
            ]
            return "\n".join(lines)

        result = self.install_result
        lines = [
            f"[bold {GRAY}]INSTALL COMPLETE[/]",
            "",
            self._kv("Installed", result.version_id, value_style=f"bold {WHITE}"),
            self._kv("Target", self._result_target(result)),
            self._kv("Location", result.location, value_style=GRAY),
            "",
        ]
        if self.install_warning:
            lines.append(self._notice_markup(("error", f"Installed, but settings.json could not be updated: {self.install_warning}")))
        else:
            lines.append(f"[{GRAY}]Selected version updated.[/]")
        lines.extend(["", f"[{GRAY}]Press Enter to return to the menu.[/]"])
        return "\n".join(lines)

    def _setting_display(self, key: str) -> str:
        if key == "username":
            return self.settings.username
        if key == "ram_mb":
            return str(self.settings.ram_mb)
        if key == "width":
            return str(self.settings.resolution_width)
        if key == "height":
            return str(self.settings.resolution_height)
        if key == "fullscreen":
            return "On" if self.settings.fullscreen else "Off"
        if key == "hide_on_launch":
            return "On" if self.settings.hide_on_launch else "Off"
        if key == "selected_version":
            return self.settings.selected_version or "None"
        return ""

    def _setting_raw_text(self, key: str) -> str:
        if key == "username":
            return self.settings.username
        if key == "ram_mb":
            return str(self.settings.ram_mb)
        if key == "width":
            return str(self.settings.resolution_width)
        if key == "height":
            return str(self.settings.resolution_height)
        return ""

    def _body_settings(self) -> str:
        lines = [
            f"[bold {GRAY}]SETTINGS[/]",
            "",
            f"[bold {WHITE}]Configure launcher[/]",
            "",
        ]
        for index, (key, label) in enumerate(SETTINGS_FIELDS):
            selected = index == self.settings_index
            if selected and self.setting_edit is not None:
                value_markup = _edit_markup(self.setting_edit, show_marker=False)
            else:
                display = self._setting_display(key)
                if selected:
                    value_style = f"bold {WHITE}"
                elif key == "selected_version" and self.settings.selected_version is None:
                    value_style = GRAY
                else:
                    value_style = WHITE
                value_markup = f"[{value_style}]{escape(display)}[/]"
            if selected:
                label_markup = f"[bold {BLACK} on {GRAY}] › {escape(label):<17} [/]"
                lines.append(f"{label_markup} {value_markup}")
            else:
                lines.append(f"   [{WHITE}]{escape(label):<17}[/] {value_markup}")
            if key == "username":
                lines.append(f"[{GRAY}]   {'UUID':<17} {offline_uuid(self.settings.username)}[/]")

        lines.append("")
        if self.settings_error:
            lines.append(self._notice_markup(("error", self.settings_error)))
        else:
            lines.append(f"[{GRAY}]Changes are saved automatically to settings.json.[/]")
        return "\n".join(lines)

    def _body_version_picker(self) -> str:
        lines = [
            f"[bold {GRAY}]SELECT VERSION[/]",
            "",
            f"[{GRAY}]Installed versions in instances/[/]",
            "",
        ]
        if not self.picker_versions:
            lines.append(f"[{GRAY}]No installed versions found. Install a version first.[/]")
            return "\n".join(lines)

        # Keep the highlighted version visible when there are many instances.
        window_size = 10
        total = len(self.picker_versions)
        start = max(0, self.picker_index - window_size // 2)
        start = min(start, max(0, total - window_size))
        end = min(total, start + window_size)
        if start > 0:
            lines.append(f"[{GRAY}]  ... {start} more above[/]")
        for index in range(start, end):
            version = self.picker_versions[index]
            if index == self.picker_index:
                lines.append(f"[bold {BLACK} on {GRAY}] › {escape(version)} [/]")
            else:
                lines.append(f"   [{WHITE}]{escape(version)}[/]")
        if end < total:
            lines.append(f"[{GRAY}]  ... {total - end} more below[/]")
        return "\n".join(lines)

    # ------------------------------------------------------------- UI actions

    def _apply_setting(self, key: str, value: Any) -> bool:
        field_name = {"width": "resolution_width", "height": "resolution_height"}.get(key, key)
        ok, error = self.store.update(**{field_name: value})
        if not ok:
            self.settings_error = error or "Could not save settings.json."
            return False
        self.settings = self.store.settings
        self.settings_error = None
        return True

    def _open_form(self, loader: str) -> None:
        self.form_loader = loader
        self.form_fields = self._form_fields_for(loader)
        self.form_index = 0
        self.form_buffers = {key: "" for key, _label, _placeholder in self.form_fields}
        self.form_edit = EditBuffer("", select_all=True)
        self.form_error = None
        self.page = PAGE_FORM
        self._refresh()

    def _sync_form_current(self) -> None:
        if self.form_fields and self.form_edit is not None:
            key = self.form_fields[self.form_index][0]
            self.form_buffers[key] = self.form_edit.text

    def _initial_install_target(self, request: InstallRequest) -> str:
        if request.loader == "NeoForge":
            derived = derive_mc_from_neoforge(request.loader_version or "")
            return f"NeoForge {request.loader_version} for Minecraft {derived}" if derived else "NeoForge"
        if request.loader == "Vanilla":
            return f"Minecraft {request.minecraft_version}"
        if request.loader_version:
            return f"{request.loader} {request.loader_version} for Minecraft {request.minecraft_version}"
        return f"{request.loader} for Minecraft {request.minecraft_version}"

    def _start_install(self, request: InstallRequest) -> None:
        self.install_request = request
        self.install_result = None
        self.install_error = None
        self.install_warning = None
        self.page = PAGE_INSTALL_PROGRESS
        self.job = start_background_job(
            "install",
            request.loader,
            "",
            lambda state: install_version(self.paths, request, state),
            target=self._initial_install_target(request),
            version_id="",
        )
        self._refresh()

    def _submit_form(self) -> None:
        values = {key: value.strip() for key, value in self.form_buffers.items()}
        if self.form_loader == "Vanilla":
            request = InstallRequest("Vanilla", minecraft_version=values["minecraft"])
        elif self.form_loader in ("Fabric", "Quilt"):
            request = InstallRequest(self.form_loader, minecraft_version=values["minecraft"])
        elif self.form_loader == "Forge":
            request = InstallRequest("Forge", minecraft_version=values["minecraft"], loader_version=values["loader"])
        else:
            request = InstallRequest("NeoForge", loader_version=values["loader"])
        self._start_install(request)

    def _form_validate_current(self) -> tuple[str | None, str | None]:
        if not self.form_fields or self.form_edit is None:
            return None, "Nothing to submit."
        key = self.form_fields[self.form_index][0]
        raw = self.form_edit.text
        if key == "minecraft":
            return validate_mc_version(raw)
        if self.form_loader == "Forge":
            mc_version = self.form_buffers.get("minecraft", "").strip()
            return validate_forge_version(mc_version, raw)
        return validate_neoforge_version(raw)

    def _submit_form_field(self) -> None:
        if self.form_edit is None:
            return
        value, error = self._form_validate_current()
        if error or value is None:
            self.form_error = error or "Invalid value."
            self.form_edit.select_end()
            self._sync_form_current()
            self._refresh()
            return

        self.form_buffers[self.form_fields[self.form_index][0]] = value
        self.form_edit.text = value
        self.form_edit.cursor = len(value)
        self.form_error = None

        if self.form_index + 1 < len(self.form_fields):
            self.form_index += 1
            next_key = self.form_fields[self.form_index][0]
            self.form_edit = EditBuffer(self.form_buffers.get(next_key, ""), select_all=True)
            self._refresh()
            return

        # A multi-field form (Forge) can switch fields with the arrow keys
        # without submitting, so re-check earlier fields before installing.
        if self.form_loader == "Forge":
            mc_raw = self.form_buffers.get("minecraft", "").strip()
            _mc_value, mc_error = validate_mc_version(mc_raw)
            if mc_error:
                self.form_index = 0
                self.form_edit = EditBuffer(mc_raw, select_all=True)
                self.form_error = mc_error
                self._sync_form_current()
                self._refresh()
                return

        self._sync_form_current()
        self._submit_form()

    def _switch_form_field(self, delta: int) -> None:
        if len(self.form_fields) <= 1 or self.form_edit is None:
            return
        self._sync_form_current()
        self.form_index = (self.form_index + delta) % len(self.form_fields)
        next_key = self.form_fields[self.form_index][0]
        self.form_edit = EditBuffer(self.form_buffers.get(next_key, ""), select_all=True)
        self.form_error = None
        self._refresh()

    def _start_play(self) -> None:
        selected = self.settings.selected_version
        if not selected:
            self.main_notice = ("error", "No version selected. Open Settings to choose an installed version.")
            self.page = PAGE_MAIN
            self._refresh()
            return

        installed = scan_installed_versions(self.paths)
        if selected not in installed:
            self.main_notice = (
                "error",
                f"Selected version '{selected}' is not installed. Install it or choose another version in Settings.",
            )
            self.page = PAGE_MAIN
            self._refresh()
            return

        if self.game_process is not None and self.game_process.poll() is None:
            running = self.game_plan.version_id if self.game_plan is not None else "Minecraft"
            self.main_notice = ("info", f"Minecraft is already running ({running}).")
            self.page = PAGE_MAIN
            self._refresh()
            return

        self.main_notice = None
        self.play_version = selected
        self.page = PAGE_PLAY_PROGRESS
        self.job = start_background_job(
            "play",
            selected,
            "",
            lambda state: prepare_launch(self.paths, self.settings, selected, state),
            target=selected,
            version_id=selected,
        )
        self._refresh()

    def _open_version_picker(self) -> None:
        self.picker_versions = scan_installed_versions(self.paths)
        current = self.settings.selected_version
        self.picker_index = self.picker_versions.index(current) if current in self.picker_versions else 0
        self.settings_error = None
        self.page = PAGE_VERSION_PICKER
        self._refresh()

    def _activate_setting(self) -> None:
        key = SETTINGS_FIELDS[self.settings_index][0]
        if key in TEXT_SETTING_KEYS:
            self.setting_edit = EditBuffer(self._setting_raw_text(key), select_all=True)
            self.settings_error = None
            self._refresh()
        elif key == "fullscreen":
            self._apply_setting(key, not self.settings.fullscreen)
            self._refresh()
        elif key == "hide_on_launch":
            self._apply_setting(key, not self.settings.hide_on_launch)
            self._refresh()
        elif key == "selected_version":
            self._open_version_picker()

    def _save_setting_edit(self) -> None:
        if self.setting_edit is None:
            return
        key = SETTINGS_FIELDS[self.settings_index][0]
        raw = self.setting_edit.text
        if key == "username":
            value, error = validate_username(raw)
        elif key == "ram_mb":
            value, error = validate_ram(raw)
        elif key == "width":
            value, error = validate_resolution(raw, "width")
        elif key == "height":
            value, error = validate_resolution(raw, "height")
        else:
            value, error = None, "This setting cannot be typed."
        self.setting_edit = None
        if error or value is None:
            self.settings_error = error or "Invalid value."
        else:
            self._apply_setting(key, value)
        self._refresh()

    def _handle_job_done(self, kind: str, result: Any, error: str | None) -> None:
        if kind == "install":
            if error is not None or not isinstance(result, InstallResult):
                message = error or "Installation failed for an unknown reason."
                self.install_error = message
                self.install_result = None
                self.install_warning = None
                self.main_notice = ("error", message)
                self.page = PAGE_INSTALL_RESULT
                self._refresh()
                return

            ok, save_error = self.store.update(selected_version=result.version_id)
            self.install_result = result
            self.install_error = None
            if ok:
                self.settings = self.store.settings
                self.install_warning = None
                self.main_notice = ("info", f"Installed and selected {result.version_id}.")
            else:
                # Keep the new selection for this session even if the disk write failed.
                self.install_warning = save_error or "Could not save settings.json."
                self.settings = replace(self.settings, selected_version=result.version_id)
                self.store.settings = self.settings
                self.main_notice = (
                    "error",
                    f"Installed {result.version_id}, but settings.json could not be updated: {self.install_warning}",
                )
            self.page = PAGE_INSTALL_RESULT
            self._refresh()
            return

        if kind == "play":
            if error is not None or not isinstance(result, LaunchPlan):
                self.main_notice = ("error", error or "Could not prepare the launch.")
                self.page = PAGE_MAIN
                self._refresh()
                return

            plan = result
            if self.settings.hide_on_launch:
                # main.py's loop runs the game after the TUI has fully exited.
                self.exit(plan)
                return

            try:
                process, _log_file = start_game(plan)
            except LaunchError as exc:
                self.main_notice = ("error", str(exc))
                self.page = PAGE_MAIN
                self._refresh()
                return
            self.game_process = process
            self.game_plan = plan
            self.main_notice = ("info", f"Minecraft is running ({plan.version_id}).")
            self.page = PAGE_MAIN
            self._refresh()

    def _tick(self) -> None:
        job = self.job
        if job is not None:
            snap = job.snapshot()
            if snap["done"]:
                self.job = None
                self._handle_job_done(job.kind, snap["result"], snap["error"])
            elif self.page in (PAGE_INSTALL_PROGRESS, PAGE_PLAY_PROGRESS):
                self._refresh()

        process = self.game_process
        if process is not None:
            return_code = process.poll()
            if return_code is not None:
                plan = self.game_plan
                self.game_process = None
                self.game_plan = None
                if plan is not None:
                    self.main_notice = describe_game_exit(int(return_code), plan, self.paths)
                    self._refresh()

    # -------------------------------------------------------------- keyboard

    def on_key(self, event: events.Key) -> None:
        key = event.key
        char = _event_char(event)

        # Ctrl+C is a safety exit from every state, including text editing.
        if key == "ctrl+c":
            event.stop()
            event.prevent_default()
            self.exit(None)
            return

        # Form fields are always being edited, so Q is a normal typed character.
        if self.page == PAGE_FORM:
            self._handle_form_key(key, char)
            event.stop()
            event.prevent_default()
            return

        # Settings text editing also needs Q as a typed character.
        if self.page == PAGE_SETTINGS and self.setting_edit is not None:
            self._handle_settings_key(key, char)
            event.stop()
            event.prevent_default()
            return

        # Everywhere else Q quits immediately.
        if char is not None and char.lower() == "q":
            event.stop()
            event.prevent_default()
            self.exit(None)
            return

        if self.page == PAGE_MAIN:
            self._handle_main_key(key)
        elif self.page == PAGE_LOADER:
            self._handle_loader_key(key)
        elif self.page == PAGE_INSTALL_RESULT:
            self._handle_install_result_key(key)
        elif self.page == PAGE_SETTINGS:
            self._handle_settings_key(key, char)
        elif self.page == PAGE_VERSION_PICKER:
            self._handle_version_picker_key(key)

        event.stop()
        event.prevent_default()

    def _handle_main_key(self, key: str) -> None:
        if key == "up":
            self.menu_index = (self.menu_index - 1) % len(MAIN_MENU)
            self._refresh()
        elif key == "down":
            self.menu_index = (self.menu_index + 1) % len(MAIN_MENU)
            self._refresh()
        elif key == "enter":
            if self.menu_index == 0:
                self._start_play()
            elif self.menu_index == 1:
                self.main_notice = None
                self.loader_index = 0
                self.page = PAGE_LOADER
                self._refresh()
            elif self.menu_index == 2:
                self.main_notice = None
                self.settings_index = 0
                self.setting_edit = None
                self.settings_error = None
                self.page = PAGE_SETTINGS
                self._refresh()
            else:
                self.exit(None)

    def _handle_loader_key(self, key: str) -> None:
        if key == "up":
            self.loader_index = (self.loader_index - 1) % len(LOADER_NAMES)
            self._refresh()
        elif key == "down":
            self.loader_index = (self.loader_index + 1) % len(LOADER_NAMES)
            self._refresh()
        elif key == "enter":
            self._open_form(LOADER_NAMES[self.loader_index])
        elif key in ("escape", "backspace"):
            self.page = PAGE_MAIN
            self._refresh()

    def _handle_form_key(self, key: str, char: str | None) -> None:
        if self.form_edit is None:
            return
        if char is not None:
            self.form_edit.insert(char, 64)
            self.form_error = None
            self._sync_form_current()
            self._refresh()
        elif key == "backspace":
            self.form_edit.backspace()
            self.form_error = None
            self._sync_form_current()
            self._refresh()
        elif key == "delete":
            self.form_edit.delete()
            self.form_error = None
            self._sync_form_current()
            self._refresh()
        elif key == "left":
            self.form_edit.move_left()
            self._refresh()
        elif key == "right":
            self.form_edit.move_right()
            self._refresh()
        elif key == "home":
            self.form_edit.move_home()
            self._refresh()
        elif key == "end":
            self.form_edit.move_end()
            self._refresh()
        elif key == "up":
            self._switch_form_field(-1)
        elif key == "down":
            self._switch_form_field(1)
        elif key == "enter":
            self._submit_form_field()
        elif key == "escape":
            self.page = PAGE_LOADER
            self.form_error = None
            self.form_edit = None
            self._refresh()

    def _handle_install_result_key(self, key: str) -> None:
        if key in ("enter", "escape", "backspace"):
            # Land on Play so a freshly installed and selected version can be
            # started with a single Enter.
            self.menu_index = 0
            self.page = PAGE_MAIN
            self._refresh()

    def _handle_settings_key(self, key: str, char: str | None) -> None:
        if self.setting_edit is not None:
            key_name = SETTINGS_FIELDS[self.settings_index][0]
            if char is not None:
                self.setting_edit.insert(char, _EDIT_LIMITS.get(key_name, 16))
                self.settings_error = None
                self._refresh()
            elif key == "backspace":
                self.setting_edit.backspace()
                self.settings_error = None
                self._refresh()
            elif key == "delete":
                self.setting_edit.delete()
                self.settings_error = None
                self._refresh()
            elif key == "left":
                self.setting_edit.move_left()
                self._refresh()
            elif key == "right":
                self.setting_edit.move_right()
                self._refresh()
            elif key == "home":
                self.setting_edit.move_home()
                self._refresh()
            elif key == "end":
                self.setting_edit.move_end()
                self._refresh()
            elif key == "enter":
                self._save_setting_edit()
            elif key == "escape":
                self.setting_edit = None
                self.settings_error = None
                self._refresh()
            return

        if key == "up":
            self.settings_index = (self.settings_index - 1) % len(SETTINGS_FIELDS)
            self.settings_error = None
            self._refresh()
        elif key == "down":
            self.settings_index = (self.settings_index + 1) % len(SETTINGS_FIELDS)
            self.settings_error = None
            self._refresh()
        elif key == "enter":
            self._activate_setting()
        elif key in ("escape", "backspace"):
            self.page = PAGE_MAIN
            self.settings_error = None
            self._refresh()

    def _handle_version_picker_key(self, key: str) -> None:
        if key == "up" and self.picker_versions:
            self.picker_index = (self.picker_index - 1) % len(self.picker_versions)
            self._refresh()
        elif key == "down" and self.picker_versions:
            self.picker_index = (self.picker_index + 1) % len(self.picker_versions)
            self._refresh()
        elif key == "enter" and self.picker_versions:
            self._apply_setting("selected_version", self.picker_versions[self.picker_index])
            self.page = PAGE_SETTINGS
            self._refresh()
        elif key in ("escape", "backspace"):
            self.page = PAGE_SETTINGS
            self._refresh()


def run_launcher(base_dir: Path) -> int:
    """Run the TUI, handling hide-while-playing by re-entering after the game exits."""
    paths = AppPaths(base_dir)
    store = SettingsStore(paths)
    _settings, startup_notice = store.load()
    notice: Notice | None = startup_notice

    while True:
        app = LauncherApp(paths, store, notice=notice)
        result = app.run()
        if isinstance(result, LaunchPlan):
            notice = run_game_hidden(result, paths.base_dir)
            continue
        return 0
