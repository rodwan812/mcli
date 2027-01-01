# MCLI Launcher

A keyboard-only, terminal-based offline Minecraft launcher built with
[Textual](https://textual.textualize.io/) and
[minecraft-launcher-lib](https://codeberg.org/JakobDev/minecraft-launcher-lib).

- Runs as `python main.py` on **Windows, Linux, macOS, and Android/Termux**
  (x86, x64, and ARM64 / aarch64).
- On Android/Termux, minecraft-launcher-lib is presented with a Linux platform
  during install/launch calls so Linux libraries and rules resolve correctly,
  and Termux Java installations are discovered automatically.
- Everything is driven from the keyboard. The interface uses a black background,
  white text and gray accents/borders/secondary text.

## Requirements

- Python 3.10 or newer
- Dependencies from `requirements.txt`:

```sh
python -m pip install -r requirements.txt
python main.py
```

The first run automatically creates `settings.json` and `instances/` in the
per-user data folder (not next to `main.py` or the executable):

- Windows: `%APPDATA%\mcli`
- Linux / Android/Termux: `~/.local/share/mcli`
- macOS: `~/Library/Application Support/mcli`

The same data folder is used when running `python main.py` during development
and when running an installed `mcli` build.

### Android / Termux

MCLI Launcher can be run and tested directly from source in Termux on ARM64
Android devices:

```sh
pkg install python openjdk-17 openjdk-21
python -m pip install -r requirements.txt
python main.py
```

- Install the Java major versions needed by the Minecraft versions you test
  (`openjdk-17` for 1.17–1.20.5, `openjdk-21` for 1.20.6–1.21.11, and a Java 25
  build for 26.x+).
- If the project is stored on shared storage, run `termux-setup-storage` first.
- The launcher TUI, Java discovery, installation, and launch-command generation
  work on Termux. Rendering the actual Minecraft window still depends on a
  working Termux display/GPU setup (for example Termux:X11 plus compatible
  graphics drivers); Minecraft has no official Android/ARM64 Linux natives.
- PyInstaller does not produce an Android package; run from source on Termux.

## Controls

| Key | Action |
| --- | --- |
| Up / Down | Move through menus, fields, settings, and versions |
| Left / Right | Move the text cursor while editing |
| Home / End | Jump to the start/end of a text field |
| Enter | Confirm, edit a setting, or advance/install |
| Esc | Go back; cancel a settings edit |
| Backspace | Delete text while editing; go back on non-editing menus |
| Delete | Delete the character under the cursor |
| Q | Quit from menus (while editing text, `q` is typed normally) |
| Ctrl+C | Emergency quit from any screen |

## Main menu

The main menu contains exactly **Play**, **Install**, **Settings**, and
**Exit**.

### Play

- Only the selected installed version from `instances/` is launched.
- Missing selection, missing instance files, and missing Java are reported in
  the TUI.
- Accounts are offline: the UUID is the version-3 UUID of
  `MD5("OfflinePlayer:<username>")` using UTF-8, and a random access token is
  generated for each launch.
- The instance folder `instances/<version_id>/` is both the game directory and
  the Minecraft directory passed to minecraft-launcher-lib.

Java is discovered automatically from `JAVA_HOME`, `JDK_HOME`, every `PATH`
entry, and common per-OS install locations, including Termux's
`$PREFIX/lib/jvm` and `/data/data/com.termux/files/usr/lib/jvm` on
Android/ARM64. Only a Java installation with the exact required major version
is accepted; newer majors are never substituted.

| Minecraft version | Required Java |
| --- | --- |
| 26.x and newer | 25 |
| 1.20.6 – 1.21.11 | 21 |
| 1.17 – 1.20.5 | 17 |
| 1.16.5 and older | 8 |

If no matching Java is found, the launcher reports:
`Java N not found, please install it`.

Resolution and fullscreen are passed through minecraft-launcher-lib's launch
options where supported. `--width`, `--height`, and `--fullscreen` are also
verified/appended on the generated command so the configured values take
effect for both old and modern version manifests.

**Hide launcher while playing** (in Settings):

- **On** (default): the TUI exits while Minecraft runs, then starts again with
  a status notice after the game exits.
- **Off**: the TUI stays open; Minecraft output goes to
  `instances/<version_id>/logs/launcher-game.log` and the launcher reports the
  exit code when the game closes.

### Install

The loader picker lists `Vanilla`, `Fabric`, `Forge`, `NeoForge`, and `Quilt`.

| Loader | Inputs | Version resolution |
| --- | --- | --- |
| Vanilla | Minecraft version | Uses the version as entered |
| Fabric | Minecraft version | Fetches the latest stable Fabric loader |
| Forge | Minecraft version, Forge version | Uses the exact Forge version |
| NeoForge | NeoForge version | Derives the Minecraft version |
| Quilt | Minecraft version | Fetches the latest stable Quilt loader |

NeoForge version mapping:

- `21.1.269` → Minecraft `1.21.1`, `21.0.167` → `1.21`, `20.4.253` → `1.20.4`
- `26.4.1.9-beta` → Minecraft `26.4.1`, `26.2.0.95` → `26.2`
- Early 1.20.1 releases such as `47.1.106` → Minecraft `1.20.1`

Each install runs in a background worker inside `instances/<version_id>/`.
The progress screen shows status text, the current file, a counter, and a
progress bar driven by minecraft-launcher-lib callbacks. Mod loader installers
use the exact required Java executable. Minecraft 26.x+ NeoForge and the early
1.20.1 NeoForge releases are not handled correctly by
minecraft-launcher-lib 8.0's mod-loader facade, so the launcher uses the same
official NeoForge installer and then minecraft-launcher-lib's vanilla install
pass for those versions.

On success, the new `version_id` is written to `selected_version` in
`settings.json` and becomes the version used by Play. On failure, the error is
shown in the TUI and the partial folder is removed if the instance was newly
created.

Version ids produced by installs look like:

- `1.21.11` (Vanilla)
- `fabric-loader-0.20.1-1.21.11` (Fabric)
- `1.21.11-forge-61.0.0` (Forge)
- `neoforge-21.1.269` or `neoforge-26.4.1.9-beta` (NeoForge)
- `1.20.1-forge-47.1.106` (early 1.20.1 NeoForge)
- `quilt-loader-0.30.2-1.21.11` (Quilt)

### Settings

Settings are stored in `settings.json`:

| Key | Default | Validation / behavior |
| --- | --- | --- |
| `username` | `Player` | 1–16 letters, numbers, or underscores; offline UUID is generated automatically |
| `ram_mb` | `2048` | Whole number from 256 to 65536 MB; passed as `-Xmx<ram>M` |
| `resolution_width` | `1280` | Whole number from 320 to 16384 |
| `resolution_height` | `720` | Whole number from 240 to 16384 |
| `fullscreen` | `false` | Toggle (`On` / `Off`) |
| `hide_on_launch` | `true` | Toggle (`On` / `Off`) |
| `selected_version` | `null` | Chosen from folders in `instances/` |

The settings screen shows the automatically derived offline UUID for the saved
username. Changes are saved atomically. If `settings.json` is corrupted, it is
kept as `settings.json.bak` and defaults are restored with a TUI notice; invalid
individual fields are reset to their defaults while valid fields are kept.

## Project layout

```text
main.py                     Entry point, platform guard, per-user data folder
launcher/
  __init__.py               App name/version constants
  app.py                    Textual app, screens, keyboard state machine, run loop
  config.py                 Paths, settings dataclass, validation, persistence
  java.py                   Cross-platform/ARM64 Java discovery and exact-major choice
  minecraft.py              Install/launch logic, worker state, progress, errors
  platforms.py              Android/Termux detection and prefix discovery
  versions.py               Minecraft version parsing, NeoForge math, Java map
installer/
  windows.iss               Inno Setup script for the Windows installer
  linux/install.sh          POSIX installer for /usr/local/bin/mcli
  linux/uninstall.sh        Removes /usr/local/bin/mcli, keeps user data
  linux/README.txt          Short Linux install instructions
requirements.txt            Pinned Textual and minecraft-launcher-lib versions
.github/workflows/build.yml PyInstaller builds and installers for Windows/Linux/macOS
README.md
```

Writable files are resolved with `pathlib` to a per-user data folder:

- Windows: `%APPDATA%\mcli`
- Linux / Android/Termux: `~/.local/share/mcli`
- macOS: `~/Library/Application Support/mcli`

`settings.json` and `instances/` live in that folder and are created
automatically on first run. They never live next to the executable, in the
current working directory, or in PyInstaller's temporary extraction folder.
OS and architecture detection uses `platform.system()`/`platform.machine()` and
Termux environment/prefix checks only where behavior differs (Java locations,
executable names, and the minecraft-launcher-lib Android compatibility layer),
and no unguarded OS-specific APIs are used.

## Installers (GitHub Actions)

`.github/workflows/build.yml` runs on manual dispatch (`workflow_dispatch`) and
on pushes to `main`. It uses a `windows-latest`, `ubuntu-latest`,
`macos-latest` matrix with Python 3.12, installs `requirements.txt` plus
PyInstaller, and builds every OS with exactly:

```sh
pyinstaller --onefile --console --name mcli main.py
```

It then creates an installer for each OS:

| OS | Packaging | Output | Uploaded artifact |
| --- | --- | --- | --- |
| Windows | Inno Setup (`installer/windows.iss`), installed with Chocolatey. Installs `mcli.exe` into Program Files, adds the folder to the user PATH, and includes an uninstaller that removes both the program and its PATH entry. | `dist/mcli-windows-installer.exe` | `mcli-windows-installer` |
| Linux | POSIX scripts from `installer/linux/` copied with `mcli` into a staging folder and archived with `tar -czf`. Works on any Linux distribution; no `.deb` or `.rpm`. | `dist/mcli-linux.tar.gz` | `mcli-linux-installer` |
| macOS | `pkgbuild` payload that installs `/usr/local/bin/mcli` with executable permissions. | `dist/mcli-macos.pkg` | `mcli-macos-installer` |

`mcli-linux.tar.gz` contains exactly `mcli`, `install.sh`, `uninstall.sh`, and
`README.txt`. Its installer copies `mcli` to `/usr/local/bin/mcli` with mode
755, uses `sudo` only when `/usr/local/bin` is not writable, and prints a
success message telling the user to open a new terminal and type `mcli`. The
uninstaller removes `/usr/local/bin/mcli` but keeps `~/.local/share/mcli`.
The workflow does not build an Android/Termux package; run from source in
Termux as described above.

## Exporting and installing

1. Push this project to GitHub (for example, to a new repository on your
   account):

   ```sh
   git init
   git add .
   git commit -m "MCLI Launcher"
   git branch -M main
   git remote add origin https://github.com/YOUR_NAME/YOUR_REPO.git
   git push -u origin main
   ```

2. On GitHub, open **Actions**, select **Build installers**, click **Run
   workflow**, choose the `main` branch, and start the run. Wait for all three
   jobs to finish. Download the artifact for your OS from the run's summary
   page. GitHub downloads artifacts as `.zip` files, so extract the zip first.
3. Install the downloaded installer for your OS, then open a **new terminal**
   and type `mcli`.

### Windows

- Download the `mcli-windows-installer` artifact, extract the zip if needed,
  and run `mcli-windows-installer.exe`. Approve the UAC prompt and follow the
  wizard.
- It installs `mcli.exe` under Program Files and adds that folder to your user
  PATH. Open a new CMD, PowerShell, or Windows Terminal window and run `mcli`.
- Uninstall from **Settings → Apps → Installed apps → MCLI Launcher** (or the
  uninstaller in the install folder). The uninstaller removes the program and
  the PATH entry it added. Your data in `%APPDATA%\mcli` is kept.

### Linux

- Download the `mcli-linux-installer` artifact, extract the zip if needed, then
  extract the archive and run the installer from inside the folder:

  ```sh
  tar -xzf mcli-linux.tar.gz
  ./install.sh
  ```

- Open a **new terminal** and type `mcli`.
- To uninstall, run `./uninstall.sh` from that same extracted folder. It
  removes `/usr/local/bin/mcli` and leaves `~/.local/share/mcli` untouched.

### macOS

- Download the `mcli-macos-installer` artifact, extract the zip if needed, and
  open `mcli-macos.pkg`. Follow the installer prompts (or run
  `sudo installer -pkg mcli-macos.pkg -target /`). It installs
  `/usr/local/bin/mcli`.
- Open a **new terminal** and type `mcli`.
- To uninstall, remove `/usr/local/bin/mcli` (for example with
  `sudo rm /usr/local/bin/mcli`). Your data in
  `~/Library/Application Support/mcli` is kept.
