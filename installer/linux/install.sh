#!/bin/sh
# Install mcli into /usr/local/bin so it can be run from any terminal.
set -eu

script_dir=$(CDPATH= cd "$(dirname "$0")" && pwd)

binary="$script_dir/mcli"
target_dir="/usr/local/bin"
target="$target_dir/mcli"

if [ ! -f "$binary" ]; then
    echo "Error: mcli binary not found next to install.sh." >&2
    echo "Extract mcli-linux.tar.gz and run ./install.sh from inside the extracted folder." >&2
    exit 1
fi

if [ -w "$target_dir" ]; then
    install -m 755 "$binary" "$target"
else
    if ! command -v sudo >/dev/null 2>&1; then
        echo "Error: /usr/local/bin is not writable and sudo is not available." >&2
        echo "Please run this script as root, for example: su -c './install.sh'" >&2
        exit 1
    fi
    sudo mkdir -p "$target_dir"
    sudo install -m 755 "$binary" "$target"
fi

echo "Installed mcli to $target."
echo "Open a new terminal and type: mcli"
