#!/bin/sh
set -eu
completion() {
    result=$?
    trap - EXIT
    if [ "${FITBAUS_CI_TOC_SUPPRESS:-0}" != 1 ]; then
        LC_ALL=C date '+TOC: %-m/%-d/%Y - %-I:%M %p' || true
    fi
    exit "$result"
}
trap completion EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if command -v python3.12 >/dev/null 2>&1; then
    python3.12 "$root/ci.py" "$@"
else
    python3 "$root/ci.py" "$@"
fi
