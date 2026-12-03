#!/usr/bin/env bash
set -euo pipefail
umask 077
if [[ $# != 1 || $1 != --confirm-stop ]]; then
    printf '%s\n' 'Requires --confirm-stop; run during an idle maintenance window.' >&2
    exit 1
fi
cd "$(dirname "$0")/.."
[[ -f .env && ! -L .env && -f compose.yaml ]] || exit 1
[[ ! -e compose.override.yaml && ! -e compose.override.yml && ! -v COMPOSE_FILE ]] || {
    printf '%s\n' 'Custom Compose configuration: use the existing cold backup procedure.' >&2
    exit 1
}
[[ ! -L backups ]] || exit 1
mkdir -p backups
backup=$(mktemp -d "$PWD/backups/c0-$(date -u +%Y%m%dT%H%M%SZ).XXXXXXXX")
cid=$(docker compose ps -q --status running transcriber)
[[ $cid =~ ^[0-9a-f]{64}$ ]] || exit 1
image=$(docker inspect --format '{{.Image}}' "$cid")
[[ $image =~ ^sha256:[0-9a-f]{64}$ ]] || exit 1
volume=$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/data"}}{{if eq .Type "volume"}}{{.Name}}{{end}}{{end}}{{end}}' "$cid")
[[ $volume =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]+$ ]] || exit 1
[[ $(docker ps -q --no-trunc --filter "volume=$volume") == "$cid" ]] || exit 1
cp -- .env compose.yaml "$backup/"
chmod 600 "$backup/.env"
printf '%s\n' "$image" > "$backup/image-id.txt"
git rev-parse HEAD > "$backup/checkout.txt"
printf 'Private backup directory: %s\n' "$backup"
restart_needed=0
cleanup() {
    local status=$?
    trap - EXIT
    if [[ $restart_needed == 1 ]]; then
        docker start "$cid" >/dev/null || status=1
    fi
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
restart_needed=1
docker stop -t 30 "$cid" >/dev/null
[[ $(docker inspect --format '{{.State.Running}}' "$cid") == false ]] || exit 1
[[ -z $(docker ps -q --filter "volume=$volume") ]] || exit 1
docker run --rm --pull never --network none --read-only \
    --cap-drop ALL --security-opt no-new-privileges \
    --mount "type=volume,source=$volume,target=/data,readonly,volume-nocopy" \
    --entrypoint tar "$image" -C /data -cf - . > "$backup/data.tar.partial"
docker start "$cid" >/dev/null
restart_needed=0
python3 scripts/consolidation-backup.py verify-cpu --archive "$backup/data.tar.partial"
mv -- "$backup/data.tar.partial" "$backup/data.tar"
printf '%s\n' 'Verified cold archive retained. Check original service health before use.'
docker compose ps
