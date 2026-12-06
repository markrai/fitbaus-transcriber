#!/usr/bin/env bash
set -euo pipefail

finish() {
    local result=$1 status color
    trap - EXIT
    if [[ "${FITBAUS_CI_TOC_SUPPRESS:-0}" != 1 ]]; then
        if [[ "$result" == 0 ]]; then
            status=PASS
            color=32
        else
            status=FAIL
            color=31
        fi
        if [[ -z "${NO_COLOR:-}" && "${TERM:-}" != dumb && ( -t 1 || "${GITHUB_ACTIONS:-}" == true ) ]]; then
            printf '\033[%smRESULT: %s (exit code %s)\033[0m\n' "$color" "$status" "$result"
        else
            printf 'RESULT: %s (exit code %s)\n' "$status" "$result"
        fi
        LC_ALL=C date '+TOC: %-m/%-d/%Y - %-I:%M %p' || true
    fi
    exit "$result"
}
trap 'finish "$?"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

usage() {
    printf '%s\n' 'Usage: bash ci.sh [all|tests|container|workbench|core|stem|renderer|full]' \
        '  all        Production tests and container (default)' \
        '  tests      Unit tests, Python compilation and shell validation' \
        '  container  Source deployment and release-image qualification' \
        '  workbench  Workbench core checks (core is an alias)' \
        '  stem       Offline STEM research tests' \
        '  renderer   Research renderer policy and real rendering checks' \
        '  full       Run all five suites'
}

if [[ $# -gt 1 ]]; then
    usage >&2
    exit 2
fi
mode=${1:-all}
case "$mode" in
    -h|--help) usage; exit 0 ;;
    all|tests|container|workbench|core|stem|renderer|full) ;;
    *) usage >&2; exit 2 ;;
esac

if [[ "$mode" == all || "$mode" == full ]]; then
    suites=(tests container)
    if [[ "$mode" == full ]]; then
        suites+=(workbench stem renderer)
    fi
    statuses=()
    aggregate=0
    for suite in "${suites[@]}"; do
        code=0
        FITBAUS_CI_TOC_SUPPRESS=1 bash ./ci.sh "$suite" </dev/null || code=$?
        if [[ "$code" == 130 || "$code" == 143 ]]; then exit "$code"; fi
        statuses+=("$code")
        if [[ "$code" != 0 ]]; then aggregate=1; fi
    done
    printf '\n=== CI SUMMARY ===\n'
    for i in "${!suites[@]}"; do
        if [[ "${statuses[i]}" == 0 ]]; then
            printf 'PASS  %s\n' "${suites[i]}"
        else
            printf 'FAIL  %s (%s)\n' "${suites[i]}" "${statuses[i]}"
        fi
    done
    if [[ "$aggregate" == 0 ]]; then printf 'LOCAL CI PASSED\n'; fi
    exit "$aggregate"
fi

case "$mode" in
    workbench|core) FITBAUS_CI_TOC_SUPPRESS=1 bash legacy-heavy/ci.sh core; exit $? ;;
    stem|renderer) FITBAUS_CI_TOC_SUPPRESS=1 bash legacy-heavy/ci.sh "$mode"; exit $? ;;
esac

if [[ "$(uname -s)" != Linux ]]; then
    printf '%s\n' 'Linux is required; on Windows use ci.bat with WSL2.' >&2
    exit 1
fi

python_bin=
for candidate in python python3.12 python3; do
    if command -v "$candidate" >/dev/null 2>&1 &&
        "$candidate" -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))'; then
        python_bin=$(command -v "$candidate")
        break
    fi
done
if [[ -z "$python_bin" ]]; then
    printf '%s\n' 'Python 3.12 is required (the same version as GitHub CI).' >&2
    exit 1
fi

scratch=$(mktemp -d)
cleanup() {
    local result=$?
    trap - EXIT
    rm -rf -- "$scratch" || result=1
    finish "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
mkdir "$scratch/bin"
ln -s "$python_bin" "$scratch/bin/python"
export PATH="$scratch/bin:$PATH"
export PYTHONDONTWRITEBYTECODE=1

if [[ "$mode" == tests ]]; then
    printf '\n=== Unit tests ===\n'
    python -m unittest discover -s tests -v
    printf '\n=== Python compilation ===\n'
    python -m compileall -q transcriber
    printf '\n=== Shell validation ===\n'
    bash -n deploy.sh
    bash -n install.sh
    bash -n scripts/verify-release-image.sh
    bash -n scripts/verify-nas-stack.sh
    bash -n ci.sh
    bash -n legacy-heavy/ci.sh
    bash -n heavy.sh
    test -x deploy.sh
    printf '\nPASS  tests\n'
    exit 0
fi

for tool in docker curl espeak-ng tar grep; do
    if ! command -v "$tool" >/dev/null; then
        printf 'Missing required tool: %s\n' "$tool" >&2
        exit 1
    fi
done
python scripts/ci-command.py 30 docker compose version
case "$(python scripts/ci-command.py 30 docker info --format '{{.OSType}}/{{.Architecture}}')" in
    linux/x86_64|linux/amd64) ;;
    *) printf '%s\n' 'The container job requires a Linux AMD64 Docker engine.' >&2; exit 1 ;;
esac

for name in $(compgen -e); do
    case "$name" in
        COMPOSE_*|TRANSCRIBER_*|AUDIOBOOKSHELF_*|FITBAUS_CI_DEADLINE) unset "$name" ;;
    esac
done

mkdir "$scratch/source"
cp -R -- .dockerignore Dockerfile LICENSE requirements-cpu.txt \
    compose.yaml compose.release.yaml compose.nas.yaml deploy.sh \
    transcriber scripts licenses tests "$scratch/source/"
cd "$scratch/source"
chmod -R go-rwx transcriber

run_id=$(python -c 'import secrets; print(secrets.token_hex(8))')
export COMPOSE_PROJECT_NAME="fitbaus-ci-$run_id"
export COMPOSE_DISABLE_ENV_FILE=1
export TRANSCRIBER_TOKEN=ci-only-not-a-production-token-0123456789
export TRANSCRIBER_LAN_BIND=127.0.0.1
export TRANSCRIBER_HOST_PORT=18764
export TRANSCRIBER_IMAGE="fitbaus-transcriber:ci-release-$run_id"
export FITBAUS_CI_RUN_ID="$run_id"
source_project=$COMPOSE_PROJECT_NAME

cleanup_container() {
    local result=$?
    trap - EXIT
    unset FITBAUS_CI_DEADLINE
    printf '\n=== CI cleanup ===\n'
    python scripts/ci-command.py 60 docker compose --project-name "$source_project" --env-file /dev/null -f compose.yaml down -v --remove-orphans --rmi local || result=1
    python scripts/ci-command.py 60 docker compose --project-name "fitbaus-release-test-$run_id" --env-file /dev/null -f compose.release.yaml down -v --remove-orphans || result=1
    python scripts/ci-command.py 60 docker compose --project-name "fitbaus-nas-test-$run_id" --env-file /dev/null -f compose.release.yaml down -v --remove-orphans || result=1
    python scripts/ci-command.py 30 docker image rm "$TRANSCRIBER_IMAGE" >/dev/null 2>&1 || true
    cd /
    rm -rf -- "$scratch" || result=1
    finish "$result"
}
trap cleanup_container EXIT

printf '\n=== Build and smoke test ===\n'
python scripts/ci-command.py 1200 ./deploy.sh
base="http://127.0.0.1:$TRANSCRIBER_HOST_PORT"
for attempt in $(seq 1 30); do
    if curl --connect-timeout 5 --max-time 15 -fsS "$base/healthz"; then break; fi
    sleep 1
done
curl --connect-timeout 5 --max-time 15 -fsS "$base/healthz"
printf '\n=== Source pairing ===\n'
python scripts/ci-command.py 30 docker compose exec -T --interactive=false transcriber python -m transcriber pair </dev/null | grep -Ex '[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}'
test "$(curl --connect-timeout 5 --max-time 15 -sS -o /dev/null -w '%{http_code}' "$base/readyz")" = 503
test "$(curl --connect-timeout 5 --max-time 15 -sS -o /dev/null -w '%{http_code}' "$base/v1/capabilities")" = 401
curl --connect-timeout 5 --max-time 15 -fsS -H "Authorization: Bearer $TRANSCRIBER_TOKEN" "$base/v1/capabilities" |
    python -c 'import json,sys; d=json.load(sys.stdin); assert d["transcription"] is False; assert d["model_present"] is True'
python scripts/ci-command.py 60 docker compose down -v --remove-orphans --rmi local

printf '\n=== Verify release image with synthetic speech ===\n'
export FITBAUS_CI_DEADLINE=$(python -c 'import time; print(time.monotonic() + 900)')
python scripts/ci-command.py 900 docker build --platform linux/amd64 --tag "$TRANSCRIBER_IMAGE" .
bash scripts/verify-release-image.sh </dev/null
unset FITBAUS_CI_DEADLINE
printf '\nPASS  container\n'
