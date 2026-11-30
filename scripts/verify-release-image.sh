#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
: "${TRANSCRIBER_IMAGE:?Set TRANSCRIBER_IMAGE}"
: "${TRANSCRIBER_TOKEN:?Set TRANSCRIBER_TOKEN}"

export COMPOSE_PROJECT_NAME="fitbaus-release-test-${FITBAUS_CI_RUN_ID:-$$}"
export TRANSCRIBER_LAN_BIND=127.0.0.1
export TRANSCRIBER_HOST_PORT=18765
export AUDIOBOOKSHELF_URL=
export AUDIOBOOKSHELF_SOURCE_ID=
compose=(docker compose --env-file /dev/null -f compose.release.yaml)
scratch=$(mktemp -d)
cleanup() {
    local result=$?
    trap - EXIT
    unset FITBAUS_CI_DEADLINE
    python scripts/ci-command.py 60 "${compose[@]}" down -v --remove-orphans || result=1
    rm -rf -- "$scratch"
    exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

python scripts/ci-command.py 30 docker compose --env-file /dev/null -f compose.yaml config --format json > "$scratch/source.json"
python scripts/ci-command.py 30 "${compose[@]}" config --format json > "$scratch/release.json"
python - "$scratch/source.json" "$scratch/release.json" <<'PY'
import json
import sys

with open(sys.argv[1]) as source_file, open(sys.argv[2]) as release_file:
    source = json.load(source_file)
    release = json.load(release_file)
assert source["services"]["transcriber"].pop("build")
assert release["services"]["transcriber"].pop("image")
assert source == release, "Source and release Compose configuration diverged"
PY

printf '\n=== Offline notation renderer qualification ===\n'
python scripts/ci-command.py 180 docker run --rm --network none --read-only \
    --tmpfs /tmp:size=16m --memory 768m --cpus 1 --pids-limit 64 \
    --cap-drop ALL --security-opt no-new-privileges:true \
    --entrypoint python "$TRANSCRIBER_IMAGE" -m transcriber.stem.renderer_smoke

printf '\n=== Release deployment and HTTP checks ===\n'
python scripts/ci-command.py 150 "${compose[@]}" up -d --no-build --pull never --wait --wait-timeout 120
curl --connect-timeout 5 --max-time 15 -fsS http://127.0.0.1:18765/healthz
test "$(curl --connect-timeout 5 --max-time 15 -sS -o /dev/null -w '%{http_code}' http://127.0.0.1:18765/readyz)" = 503
test "$(curl --connect-timeout 5 --max-time 15 -sS -o /dev/null -w '%{http_code}' http://127.0.0.1:18765/v1/capabilities)" = 401
curl --connect-timeout 5 --max-time 15 -fsS -H "Authorization: Bearer $TRANSCRIBER_TOKEN" http://127.0.0.1:18765/v1/capabilities |
    python -c 'import json,sys; d=json.load(sys.stdin); assert d["transcription"] is False; assert d["model_present"] is True; assert d["default_model"] == "tiny"; assert [(m["id"],m["installed"]) for m in d["models"]] == [("tiny",True),("base",False),("small",False)]'
printf '\n=== Pairing check ===\n'
python scripts/ci-command.py 30 "${compose[@]}" exec -T --interactive=false transcriber python -m transcriber pair </dev/null | grep -Ex '[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}'

printf '\n=== Release doctor and configuration ===\n'
doctor_status=0
python scripts/ci-command.py 30 "${compose[@]}" exec -T --interactive=false transcriber python -m transcriber doctor > "$scratch/doctor.json" || doctor_status=$?
if [[ "$doctor_status" != 1 ]]; then
    printf 'Expected doctor to report not ready, got exit status %s\n' "$doctor_status" >&2
    exit 1
fi
python -c 'import json,sys; d=json.load(open(sys.argv[1])); assert not d["ready"]; assert d["readiness"]["reason"] == "source_not_configured"' "$scratch/doctor.json"
python scripts/ci-command.py 120 "${compose[@]}" run --rm --no-deps --pull never -T --interactive=false \
    -e AUDIOBOOKSHELF_URL=http://192.168.1.20:13378 -e AUDIOBOOKSHELF_SOURCE_ID=ci-source \
    transcriber check-config
printf '\n=== Release backup and persistence ===\n'
python scripts/ci-command.py 30 "${compose[@]}" exec -T --interactive=false transcriber python -c 'from pathlib import Path; Path("/data/backup-probe").write_text("persistent")'
python scripts/ci-command.py 60 "${compose[@]}" stop -t 30 transcriber
python scripts/ci-command.py 120 "${compose[@]}" run --rm --no-deps --pull never -T --interactive=false --entrypoint tar transcriber -C /data -cf - . > "$scratch/backup.tar"
tar -tf "$scratch/backup.tar" | grep -Fx './backup-probe'
test "$(tar -xOf "$scratch/backup.tar" ./backup-probe)" = persistent
python scripts/ci-command.py 150 "${compose[@]}" up -d --no-build --pull never --wait --wait-timeout 120
python scripts/ci-command.py 30 "${compose[@]}" exec -T --interactive=false transcriber python -c 'from pathlib import Path; assert Path("/data/backup-probe").read_text() == "persistent"'

printf '\n=== Offline model verification ===\n'
espeak-ng -s 140 -w "$scratch/narration.wav" "Good morning. The sun is shining. This is a test of audiobook transcription."
chmod 644 "$scratch/narration.wav"
python scripts/ci-command.py 30 "${compose[@]}" exec -T --interactive=false transcriber python -c 'from pathlib import Path; from transcriber.model import model_directory; p=model_directory(Path("/data")); assert p.is_relative_to("/opt/fitbaus-models"); assert not Path("/data/models").exists()'
python scripts/ci-command.py 120 "${compose[@]}" run --rm --no-deps --pull never -T --interactive=false -e HF_HUB_OFFLINE=1 transcriber prepare-model
python scripts/ci-command.py 30 "${compose[@]}" exec -T --interactive=false transcriber python -c 'from pathlib import Path; assert not Path("/data/models").exists()'
for probe in verify_cpu.py verify_api.py; do
    printf '\n=== Running %s ===\n' "$probe"
    python scripts/ci-command.py 600 "${compose[@]}" run --rm --no-deps --pull never -T --interactive=false --entrypoint python \
        -e HF_HUB_OFFLINE=1 -e PYTHONPATH=/app \
        -v "$scratch/narration.wav:/narration.wav:ro" \
        -v "$PWD/tests/$probe:/probe.py:ro" transcriber /probe.py /narration.wav
done

printf '\n=== NAS stack verification ===\n'
bash scripts/verify-nas-stack.sh </dev/null
