#!/usr/bin/env bash
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
runtime=${FITBAUS_HEAVY_PYTHON:-}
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
