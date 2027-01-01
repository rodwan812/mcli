#!/bin/sh
# Remove mcli from /usr/local/bin. User data in ~/.local/share/mcli is kept.
set -eu

target_dir="/usr/local/bin"
target="$target_dir/mcli"

if [ ! -e "$target" ]; then
    echo "mcli is not installed at $target; nothing to remove."
    echo "Your launcher data in ~/.local/share/mcli was left untouched."
    exit 0
fi

if [ -w "$target_dir" ]; then
    rm -f "$target"
else
    if ! command -v sudo >/dev/null 2>&1; then
        echo "Error: /usr/local/bin is not writable and sudo is not available." >&2
        echo "Please run this script as root, for example: su -c './uninstall.sh'" >&2
        exit 1
    fi
    sudo rm -f "$target"
fi

echo "Removed $target."
echo "Your launcher data in ~/.local/share/mcli was left untouched."
