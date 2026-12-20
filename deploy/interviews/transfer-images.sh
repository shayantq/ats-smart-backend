#!/usr/bin/env bash
# انتقال تصاویر رسانه به Docker سرور با حساب کاربری عادی CI.
# ورود تصاویر به Kubernetes و آماده‌سازی Secretها با حساب مدیریتی سرور انجام می‌شود.
set -euo pipefail
project=${DEPLOY_PATH:?}
requested="$project/secrets/interview-media-requested"
configured="$project/secrets/interview-video.env"
if ! ssh production "test -f '$requested'"; then
    exit 0
fi
if ssh production "test -r '$configured' && test -s '$project/secrets/interview-ca.pem'"; then
    exit 0
fi
for image in livekit/livekit-server:v1.14.1 livekit/egress:v1.15.0 pgsty/silo:RELEASE.2026-12-16T00-00-00Z coturn/coturn:4.19.2-r0; do
    bash deploy/transfer-release-images.sh "$image"
done
ssh production "touch '$project/secrets/interview-media-images-ready'"
echo 'Media images are ready for Kubernetes import.'
for _ in $(seq 1 120); do
    if ssh production "test -r '$configured' && test -s '$project/secrets/interview-ca.pem'"; then
        exit 0
    fi
    sleep 5
done
echo 'Interview media configuration did not become ready.' >&2
exit 1
