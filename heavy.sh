#!/usr/bin/env bash
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
runtime=${FITBAUS_HEAVY_PYTHON:-}

mac_error() {
    printf '%s\n' "$1" 'See docs/NARRATOR.md for Apple Silicon setup, or set FITBAUS_HEAVY_PYTHON explicitly.' >&2
    exit 1
}

if [[ -z "$runtime" && $(uname -s) == Darwin ]]; then
    [[ $(uname -m) == arm64 ]] || mac_error 'Native Apple Silicon terminal required for automatic MLX discovery.'
    config=${FITBAUS_NARRATOR_CONFIG:-"$HOME/Library/Application Support/FitBaus/narrator.json"}
    if [[ "$config" != /* || ! -f "$config" || ! -r "$config" ]]; then
        mac_error 'Private macOS Narrator configuration not found or not readable.'
    fi
    size=$(wc -c < "$config")
    if (( size == 0 || size > 16384 )); then
        mac_error 'Private macOS Narrator configuration is empty or oversized.'
    fi
    if ! backend=$(plutil -extract backend raw -expect string -n -o - -- "$config" 2>/dev/null && printf '.'); then
        mac_error 'Cannot read the configured macOS Narrator backend.'
    fi
    [[ "$backend" == mlx. ]] || mac_error 'Private macOS Narrator configuration must select the MLX backend.'
    if ! value=$(plutil -extract python raw -expect string -n -o - -- "$config" 2>/dev/null && printf '.'); then
        mac_error 'Cannot read the configured MLX Python executable.'
    fi
    runtime=${value%.}
    if [[ "$runtime" != /* || "$runtime" == *$'\n'* || "$runtime" == *$'\r'* || ! -f "$runtime" || ! -x "$runtime" ]]; then
        mac_error 'Configured MLX Python must be an existing absolute executable path.'
    fi
    if ! "$runtime" -I -B -c 'import importlib.util, platform, sys; sys.exit(0 if sys.version_info[:2] == (3, 12) and sys.platform == "darwin" and platform.machine() == "arm64" and importlib.util.find_spec("mlx") is not None and importlib.util.find_spec("mlx_audio") is not None else 1)' >/dev/null 2>&1; then
        mac_error 'Configured MLX Python must be native arm64 Python 3.12 with MLX and MLX-Audio installed.'
    fi
fi
if [[ -z "$runtime" ]]; then
    for candidate in "$root/../fitbaus-heavy-transcriber/.venv/bin/python" "$root/legacy-heavy/.venv/bin/python" "$root/.venv/bin/python"; do
        if [[ -x "$candidate" ]]; then
            runtime=$candidate
            break
        fi
    done
fi
if [[ -z "$runtime" ]]; then
    printf '%s\n' 'GPU virtual environment not found. Set FITBAUS_HEAVY_PYTHON to an existing Python 3.12 executable or prepare legacy-heavy/.venv using Python 3.12 and legacy-heavy/requirements.txt.' >&2
    exit 1
fi
if [[ ! -f "$runtime" || ! -x "$runtime" ]]; then
    printf '%s\n' 'Configured GPU Python executable not found or not executable. Check FITBAUS_HEAVY_PYTHON.' >&2
    exit 1
fi
exec "$runtime" -B "$root/scripts/launch-heavy.py" "$@"
