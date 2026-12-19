#!/usr/bin/env bash
# نصب کنترل‌شده کلاستر رسانه کنار استقرار موجود Docker.
set -euo pipefail
umask 077

root=/opt/ats-interview-k8s
unit=ats-interview-k3s.service
release='v1.35.5%2Bk3s1'

if [[ $(id -u) != 0 ]]; then
    echo 'error=root_required'
    exit 1
fi
if systemctl list-unit-files "$unit" --no-legend | grep -q "$unit"; then
    echo 'error=existing_interview_cluster_requires_review'
    exit 1
fi
if command -v k3s >/dev/null || [[ -d /var/lib/rancher/k3s/server ]]; then
    echo 'error=existing_cluster_requires_review'
    exit 1
fi
available=$(awk '/MemAvailable:/ {print int($2/1024)}' /proc/meminfo)
disk=$(df -Pm / | awk 'NR==2 {print $4}')
if (( available < 1536 || disk < 8192 )); then
    echo 'error=capacity_guard'
    exit 1
fi
mkdir -p "$root/bin" "$root/cache" "$root/preflight"
docker ps --format '{{.ID}}' > "$root/preflight/container-ids"
iptables-save > "$root/preflight/iptables.before"
ufw status > "$root/preflight/ufw.before"
printf 'available_mib=%s\ndisk_mib=%s\n' "$available" "$disk" > "$root/preflight/resources"

echo 'stage=download'
curl --fail --location --silent --show-error --connect-timeout 10 --max-time 180 \
    "https://github.com/k3s-io/k3s/releases/download/$release/k3s" -o "$root/cache/k3s"
curl --fail --location --silent --show-error --connect-timeout 10 --max-time 30 \
    "https://github.com/k3s-io/k3s/releases/download/$release/sha256sum-amd64.txt" -o "$root/cache/checksums"
(
    cd "$root/cache"
    awk '$2 == "k3s" {print}' checksums | sha256sum --check --status
)
install -m 0755 "$root/cache/k3s" "$root/bin/k3s"

cat > "$root/k3s.yaml" <<'YAML'
data-dir: /var/lib/ats-interview-k3s
write-kubeconfig: /opt/ats-interview-k8s/kubeconfig.yaml
write-kubeconfig-mode: "0600"
secrets-encryption: true
cluster-cidr: 10.42.0.0/16
service-cidr: 10.43.0.0/16
disable:
  - traefik
  - servicelb
  - metrics-server
kubelet-arg:
  - system-reserved=cpu=1,memory=2Gi
  - eviction-hard=memory.available<256Mi,nodefs.available<15%
YAML

# فقط دسترسی داخلی کلاستر باز می‌شود؛ API مدیریتی روی اینترنت باز نمی‌شود.
ufw allow from 10.42.0.0/16 to any port 6443 proto tcp comment 'ATS interview cluster API' >/dev/null
ufw allow from 10.42.0.0/16 to any port 10250 proto tcp comment 'ATS interview kubelet' >/dev/null
ufw route allow from 10.42.0.0/16 to 10.42.0.0/16 comment 'ATS interview pod routing' >/dev/null
ufw route allow from 10.42.0.0/16 to any port 443 proto tcp comment 'ATS interview HTTPS egress' >/dev/null
ufw route allow from 10.42.0.0/16 to any port 53 proto udp comment 'ATS interview DNS egress' >/dev/null
ufw route allow from 10.42.0.0/16 to any port 53 proto tcp comment 'ATS interview DNS TCP' >/dev/null

cat > "/etc/systemd/system/$unit" <<'UNIT'
[Unit]
Description=ATS interview Kubernetes control plane
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=notify
Environment=GOMEMLIMIT=512MiB
ExecStart=/opt/ats-interview-k8s/bin/k3s server --config /opt/ats-interview-k8s/k3s.yaml
Restart=on-failure
RestartSec=5
KillMode=process
Delegate=yes
LimitNOFILE=1048576
TasksMax=infinity
CPUQuota=100%
MemoryHigh=768M
MemoryMax=1G
TimeoutStartSec=240

[Install]
WantedBy=multi-user.target
UNIT

rollback() {
    systemctl stop "$unit" || true
    systemctl disable "$unit" >/dev/null 2>&1 || true
    echo 'error=cluster_start_aborted_existing_services_preserved'
}
trap rollback ERR
systemctl daemon-reload
available=$(awk '/MemAvailable:/ {print int($2/1024)}' /proc/meminfo)
if (( available < 1536 )); then
    echo 'error=capacity_changed_before_start'
    exit 1
fi
echo 'stage=start_control_plane'
systemctl start "$unit"
for _ in $(seq 1 60); do
    if "$root/bin/k3s" kubectl --kubeconfig "$root/kubeconfig.yaml" get nodes --no-headers 2>/dev/null | grep -q ' Ready '; then
        break
    fi
    sleep 2
done
"$root/bin/k3s" kubectl --kubeconfig "$root/kubeconfig.yaml" wait --for=condition=Ready node --all --timeout=90s
while read -r container; do
    [[ $(docker inspect --format '{{.State.Running}}' "$container") == true ]]
    health=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$container")
    [[ "$health" != unhealthy ]]
done < "$root/preflight/container-ids"
systemctl enable "$unit" >/dev/null
trap - ERR
echo 'cluster_ready=1'
