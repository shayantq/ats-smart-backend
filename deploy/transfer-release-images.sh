#!/usr/bin/env bash
# انتقال نسخه مشخص ایمیج از Docker Hub به سرور با بررسی هویت تصویر.
set -euo pipefail
project=${DEPLOY_PATH:?}
for image in "$@"; do
    timeout 300 docker pull --platform linux/amd64 "$image" >/dev/null
    expected=$(docker image inspect --format '{{.Id}}' "$image")
    actual=$(ssh production "docker image inspect --format '{{.Id}}' '$image' 2>/dev/null" || true)
    if [[ "$expected" == "$actual" ]]; then
        echo 'Image already present and verified.'
        continue
    fi
    size=$(docker image inspect --format '{{.Size}}' "$image")
    free=$(ssh production "df -B1 --output=avail '$project' | tail -1" | tr -d ' ')
    (( free - size > 10737418240 )) || { echo 'Insufficient disk reserve' >&2; exit 1; }
    timeout 900 bash -o pipefail -c 'docker save "$1" | gzip -1 | ssh production "gzip -dc | docker load"' _ "$image"
    actual=$(ssh production "docker image inspect --format '{{.Id}}' '$image'")
    [[ "$expected" == "$actual" ]] || { echo 'Image identity mismatch' >&2; exit 1; }
done
