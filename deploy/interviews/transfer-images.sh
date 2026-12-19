#!/usr/bin/env bash
# انتقال فقط تصاویر رسانه از Docker Hub با Runner، زمانی که Registry سرور پاسخ نمی‌دهد.
set -euo pipefail
if ! ssh production 'systemctl is-active --quiet ats-interview-k3s && test -f /opt/ats-interview-k8s/enable-media'; then
    exit 0
fi
for image in livekit/livekit-server:v1.14.1 livekit/egress:v1.15.0 pgsty/silo:RELEASE.2026-12-16T00-00-00Z coturn/coturn:4.19.2-r0; do
    if ssh production "/opt/ats-interview-k8s/bin/k3s ctr images ls -q | grep -Fxq 'docker.io/$image'"; then
        continue
    fi
    docker pull --platform linux/amd64 "$image" >/dev/null
    archive=$(mktemp)
    docker save -o "$archive" "$image"
    digest=$(sha256sum "$archive" | awk '{print $1}')
    remote="/opt/ats-interview-k8s/cache/image-$digest.tar"
    ssh production "touch '$remote'"
    for attempt in 1 2 3; do
        if printf 'reput "%s" "%s"\n' "$archive" "$remote" | sftp -b - production; then
            break
        fi
        [[ "$attempt" != 3 ]]
    done
    ssh production "echo '$digest  $remote' | sha256sum -c - && /opt/ats-interview-k8s/bin/k3s ctr images import --platform linux/amd64 '$remote' && rm -f '$remote'"
    rm -f "$archive"
done
