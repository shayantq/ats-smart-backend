#!/usr/bin/env bash
# اجرای یک آزمایش صوت با پایش منابع میزبان مشترک.
set -euo pipefail
umask 077

here=$(cd -- "$(dirname -- "$0")" && pwd)
compose=(docker compose --env-file "$here/pilot-compose.env" -f "$here/compose.yml" -f "$here/compose.pilot.yml" -p ats-audio-pilot --profile audio)
reports="$here/reports/pilot"
mkdir -p "$reports"
exec 9>"$reports/pilot.lock"
flock -n 9 || { echo 'audio_pilot_already_running'; exit 1; }
available_mib() { awk '/^MemAvailable:/{print int($2/1024)}' /proc/meminfo; }
if (( $(available_mib) < 1250 )); then
    echo 'pilot_insufficient_available_memory'
    exit 1
fi

action=${1:-}
volumes=()
case "$action" in
    preflight)
        fixture=$(realpath -- "${2:?Provide the synthetic WAV file}")
        test -f "$fixture"
        volumes=(--volume "$fixture:/fixtures/synthetic.wav:ro")
        command=(preflight --smoke-file /fixtures/synthetic.wav)
        deadline_sec=240
        ;;
    run)
        interview=${2:?Provide the selected interview UUID}
        [[ "$interview" =~ ^[[:xdigit:]]{8}-[[:xdigit:]]{4}-[[:xdigit:]]{4}-[[:xdigit:]]{4}-[[:xdigit:]]{12}$ ]]
        read -r boundary < "$reports/pilot-boundary.ms"
        [[ "$boundary" =~ ^[0-9]+$ ]]
        command=(run --interview-id "$interview" --after-ms "$boundary")
        deadline_sec=660
        ;;
    *) echo 'Usage: run-pilot.sh preflight SYNTHETIC_WAV | run INTERVIEW_UUID'; exit 2 ;;
esac

stamp=$(date +%s)-$$
name="ats-audio-pilot-$stamp"
"${compose[@]}" config --quiet
mapfile -t watched < <(docker ps --filter label=com.docker.compose.service=backend_api --filter label=com.docker.compose.project=ats-smart -q)
if (( ${#watched[@]} == 0 )); then echo 'pilot_backend_not_found'; exit 1; fi
mapfile -t shared_web < <(docker ps --filter label=com.docker.compose.service=web --filter label=com.docker.compose.project=logitrack -q)
watched+=("${shared_web[@]}")
healthy() {
    local container
    for container in "${watched[@]}"; do
        test "$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$container")" = healthy || return 1
    done
}
healthy || { echo 'pilot_backend_unhealthy'; exit 1; }

"${compose[@]}" run --detach --no-deps --pull never --name "$name" "${volumes[@]}" audio-analytics python -m app.audio_analytics.pilot "${command[@]}" >/dev/null
trap 'docker stop --time 10 "$name" >/dev/null 2>&1 || true' EXIT
trap 'exit 130' INT TERM
started=$SECONDS
minimum=$(available_mib)
peak_bytes=-1
pressure=0
reason=none
previous_swap=$(awk '$1=="pswpin"{print $2}' /proc/vmstat)
while [[ $(docker inspect --format '{{.State.Running}}' "$name") == true ]]; do
    available=$(available_mib)
    (( available < minimum )) && minimum=$available
    pid=$(docker inspect --format '{{.State.Pid}}' "$name")
    if [[ -r /proc/$pid/cgroup ]]; then
        relative=$(awk -F: '$1==0{print $3}' "/proc/$pid/cgroup" 2>/dev/null || true)
        peak_file="/sys/fs/cgroup$relative/memory.peak"
        if [[ -n "$relative" && -r "$peak_file" ]]; then
            sample=$(cat "$peak_file" 2>/dev/null || true)
            if [[ "$sample" =~ ^[0-9]+$ ]] && (( sample > peak_bytes )); then peak_bytes=$sample; fi
        fi
    fi
    swap=$(awk '$1=="pswpin"{print $2}' /proc/vmstat)
    if (( available < 550 || swap - previous_swap > 4096 )); then
        pressure=$((pressure + 1))
    else
        pressure=0
    fi
    if (( pressure >= 2 )); then reason=host_memory_pressure; fi
    if ! healthy; then reason=backend_unhealthy; fi
    if (( SECONDS - started > deadline_sec )); then reason=deadline; fi
    if [[ "$reason" != none ]]; then
        docker stop --time 10 "$name" >/dev/null
        break
    fi
    previous_swap=$swap
    sleep 3
done
docker logs "$name" > "$reports/$stamp.log" 2>&1
read -r exit_code oom memory_limit cpu_limit < <(docker inspect --format '{{.State.ExitCode}} {{.State.OOMKilled}} {{.HostConfig.Memory}} {{.HostConfig.NanoCpus}}' "$name")
if (( peak_bytes < 0 )); then peak_bytes=unverified; fi
printf 'exit=%s oom_killed=%s memory_limit_bytes=%s cpu_nanocpus=%s minimum_host_mib=%s peak_cgroup_bytes=%s stop_reason=%s\n' \
    "$exit_code" "$oom" "$memory_limit" "$cpu_limit" "$minimum" "$peak_bytes" "$reason"
tail -n 20 "$reports/$stamp.log"
if [[ "$exit_code" == 0 && "$reason" == none && "$action" == preflight ]]; then
    python3 - "$reports/$stamp.log" "$reports/pilot-boundary.ms" <<'PY'
import json
from pathlib import Path
import sys
report = json.loads(Path(sys.argv[1]).read_text().splitlines()[-1])
if report.get("status") != "ready" or not isinstance(report.get("after_ms"), int):
    raise SystemExit("invalid_preflight_report")
boundary = Path(sys.argv[2])
if boundary.exists():
    # مرزی که قبل از مصاحبهٔ آزمایشی ثبت شده، پس از تکمیل مدل حفظ می‌شود.
    if not 0 < int(boundary.read_text()) <= report["after_ms"]:
        raise SystemExit("invalid_pilot_boundary")
else:
    boundary.write_text(str(report["after_ms"]) + "\n")
PY
fi
docker rm "$name" >/dev/null
trap - EXIT INT TERM
healthy || exit 1
[[ "$reason" == none ]] || exit 1
exit "$exit_code"
