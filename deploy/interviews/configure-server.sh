#!/usr/bin/env bash
# آماده‌سازی یک‌باره رسانه روی Kubernetes همین سرور، پس از آماده‌شدن تصاویر.
set -euo pipefail
umask 077
root=/opt/ats-interview-k8s
project=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
namespace=ats-interviews
domain=${INTERVIEW_PUBLIC_DOMAIN:?}
cert=${INTERVIEW_TURN_CERT:?}
key=${INTERVIEW_TURN_KEY:?}
kube() { "$root/bin/k3s" kubectl --kubeconfig "$root/kubeconfig.yaml" "$@"; }
host_ip=$(docker network inspect ats_network --format '{{range .IPAM.Config}}{{.Gateway}}{{end}}')
public_ip=$(ip -4 route get 1.1.1.1 | awk '{for(i=1;i<=NF;i++) if($i=="src") print $(i+1)}')
[[ -n "$host_ip" && -n "$public_ip" && -s "$cert" && -s "$key" ]]
openssl x509 -in "$cert" -checkhost "$domain" -noout >/dev/null
mkdir -p "$root/config" "$project/secrets"
config="$root/config"
available=$(awk '/MemAvailable:/ {print int($2/1024)}' /proc/meminfo)
if (( available < 1024 )); then
    echo 'error=insufficient_available_memory'
    exit 1
fi
docker ps --format '{{.ID}}' > "$config/existing-containers"
check_existing_services() {
    local container health
    while read -r container; do
        [[ $(docker inspect --format '{{.State.Running}}' "$container") == true ]] || return 1
        health=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$container")
        [[ "$health" != unhealthy ]] || return 1
    done < "$config/existing-containers"
    local memory
    memory=$(awk '/MemAvailable:/ {print int($2/1024)}' /proc/meminfo)
    (( memory >= 384 ))
}
stop_new_media() {
    kube -n "$namespace" scale deployment/interview-sfu deployment/interview-egress deployment/interview-turn \
        statefulset/interview-storage statefulset/interview-redis --replicas=0 >/dev/null 2>&1 || true
    echo 'error=media_setup_stopped'
}
if [[ ! -s "$config/credentials.env" ]]; then
    printf 'api_key=%s\napi_secret=%s\nturn_secret=%s\ns3_user=%s\ns3_password=%s\nkms_secret=%s\n' \
        "$(openssl rand -hex 12)" "$(openssl rand -hex 32)" "$(openssl rand -hex 32)" \
        "$(openssl rand -hex 16)" "$(openssl rand -hex 32)" "$(openssl rand -base64 32)" > "$config/credentials.env"
fi
source "$config/credentials.env"
if [[ ! -s "$config/ca.pem" ]]; then
    openssl req -x509 -newkey rsa:3072 -nodes -days 3650 -subj '/CN=ATS Interview Storage CA' \
        -keyout "$config/ca.key" -out "$config/ca.pem" 2>/dev/null
fi
if [[ ! -s "$config/storage.crt" ]]; then
    openssl req -new -newkey rsa:2048 -nodes -subj '/CN=ATS Interview Storage' \
        -keyout "$config/storage.key" -out "$config/storage.csr" 2>/dev/null
    printf 'subjectAltName=IP:%s\nextendedKeyUsage=serverAuth\n' "$host_ip" > "$config/storage.ext"
    openssl x509 -req -in "$config/storage.csr" -CA "$config/ca.pem" -CAkey "$config/ca.key" \
        -CAcreateserial -out "$config/storage.crt" -days 825 -sha256 -extfile "$config/storage.ext" 2>/dev/null
fi
cat > "$config/livekit.yaml" <<YAML
port: 7880
redis:
  address: interview-redis.ats-interviews.svc.cluster.local:6379
keys:
  $api_key: $api_secret
room:
  auto_create: false
webhook:
  api_key: $api_key
  urls:
    - https://$domain/api/v1/interview-rooms/webhook/livekit
rtc:
  node_ip: $public_ip
  use_external_ip: false
  tcp_port: 7881
  udp_port: 7882
  turn_servers:
    - host: $domain
      port: 3478
      protocol: udp
      secret: $turn_secret
    - host: $domain
      port: 3478
      protocol: tcp
      secret: $turn_secret
    - host: $domain
      port: 5349
      protocol: tls
      secret: $turn_secret
logging:
  level: warn
YAML
cat > "$config/egress.yaml" <<YAML
api_key: $api_key
api_secret: $api_secret
ws_url: ws://127.0.0.1:7880
insecure: true
health_port: 17982
redis:
  address: interview-redis.ats-interviews.svc.cluster.local:6379
cpu_cost:
  track_composite_cpu_cost: 2.0
  track_cpu_cost: 0.25
logging:
  level: warn
YAML
cat > "$config/turnserver.conf" <<CONF
listening-port=3478
tls-listening-port=5349
listening-ip=$public_ip
relay-ip=$public_ip
external-ip=$public_ip
min-port=49160
max-port=49200
fingerprint
use-auth-secret
static-auth-secret=$turn_secret
realm=$domain
cert=/etc/turn-tls/tls.crt
pkey=/etc/turn-tls/tls.key
no-cli
no-loopback-peers
no-multicast-peers
denied-peer-ip=10.0.0.0-10.255.255.255
denied-peer-ip=172.16.0.0-172.31.255.255
denied-peer-ip=192.168.0.0-192.168.255.255
denied-peer-ip=169.254.0.0-169.254.255.255
no-tlsv1
no-tlsv1_1
total-quota=8
user-quota=4
CONF
printf 'MINIO_ROOT_USER=%s\nMINIO_ROOT_PASSWORD=%s\nMINIO_KMS_SECRET_KEY=interview-key:%s\nINTERVIEW_HOST_IP=%s\n' \
    "$s3_user" "$s3_password" "$kms_secret" "$host_ip" > "$config/storage.env"

kube apply -f "$project/k8s/overlays/interviews-server/namespace.yaml"
kube -n "$namespace" create secret generic interview-media-config \
    --from-file="$config/livekit.yaml" --from-file="$config/egress.yaml" --from-file="$config/turnserver.conf" \
    --from-file=storage-ca.pem="$config/ca.pem" --dry-run=client -o yaml | kube apply -f -
kube -n "$namespace" create secret generic interview-object-storage --from-env-file="$config/storage.env" \
    --dry-run=client -o yaml | kube apply -f -
kube -n "$namespace" create secret generic interview-storage-tls \
    --from-file=public.crt="$config/storage.crt" --from-file=private.key="$config/storage.key" \
    --from-file=ca.crt="$config/ca.pem" \
    --dry-run=client -o yaml | kube apply -f -
kube -n "$namespace" create secret tls interview-turn-tls --cert="$cert" --key="$key" \
    --dry-run=client -o yaml | kube apply -f -
trap stop_new_media ERR
kube apply -k "$project/k8s/overlays/interviews-server"
for resource in statefulset/interview-redis statefulset/interview-storage deployment/interview-sfu deployment/interview-egress deployment/interview-turn; do
    ready=false
    for _ in $(seq 1 40); do
        check_existing_services
        if kube -n "$namespace" rollout status "$resource" --timeout=3s >/dev/null 2>&1; then
            ready=true
            break
        fi
    done
    [[ "$ready" == true ]]
done

# فایروال فقط برای رسانه عمومی و دسترسی خصوصی از شبکه ATS باز می‌شود.
ufw allow 7881/tcp comment 'ATS interview RTC TCP' >/dev/null
ufw allow 7882/udp comment 'ATS interview RTC UDP' >/dev/null
ufw allow 3478/tcp comment 'ATS interview TURN TCP' >/dev/null
ufw allow 3478/udp comment 'ATS interview TURN UDP' >/dev/null
ufw allow 5349/tcp comment 'ATS interview TURN TLS' >/dev/null
ufw allow 49160:49200/udp comment 'ATS interview TURN relay' >/dev/null
subnet=$(docker network inspect ats_network --format '{{range .IPAM.Config}}{{.Subnet}}{{end}}')
ufw allow from "$subnet" to "$host_ip" port 7880 proto tcp comment 'ATS interview private signaling' >/dev/null
ufw allow from "$subnet" to "$host_ip" port 9000 proto tcp comment 'ATS interview private storage' >/dev/null

# ساخت bucket با حساب محلی و بررسی رمزنگاری قبل از ساخت فایل فعال‌سازی.
kube -n "$namespace" exec statefulset/interview-storage -- sh -ec '
    export MC_CONFIG_DIR=/tmp/ats-interview-mc
    mkdir -p "$MC_CONFIG_DIR/certs/CAs"
    cp /etc/object-tls/ca.crt "$MC_CONFIG_DIR/certs/CAs/storage.crt"
    mcli --config-dir "$MC_CONFIG_DIR" alias set local "https://$INTERVIEW_HOST_IP:9000" "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
    mcli --config-dir "$MC_CONFIG_DIR" mb --ignore-existing local/ats-interview-recordings >/dev/null
    mcli --config-dir "$MC_CONFIG_DIR" anonymous set none local/ats-interview-recordings >/dev/null
    mcli --config-dir "$MC_CONFIG_DIR" encrypt set sse-s3 local/ats-interview-recordings >/dev/null
    mcli --config-dir "$MC_CONFIG_DIR" encrypt info local/ats-interview-recordings >/dev/null
'
install -m 0644 "$config/ca.pem" "$project/secrets/interview-ca.pem"
cat > "$config/interview-video.env" <<ENV
INTERVIEW_VIDEO_ENABLED=true
INTERVIEW_HOST_IP=$host_ip
INTERVIEW_LIVEKIT_URL=http://$host_ip:7880
INTERVIEW_LIVEKIT_PUBLIC_URL=wss://$domain
INTERVIEW_LIVEKIT_API_KEY=$api_key
INTERVIEW_LIVEKIT_API_SECRET=$api_secret
INTERVIEW_RECORDING_S3_BUCKET=ats-interview-recordings
INTERVIEW_RECORDING_S3_ENDPOINT=https://$host_ip:9000
INTERVIEW_RECORDING_S3_ACCESS_KEY=$s3_user
INTERVIEW_RECORDING_S3_SECRET_KEY=$s3_password
INTERVIEW_MAX_ACTIVE_ROOMS=1
ENV
owner=$(stat -c '%u' "$project/secrets")
group=$(stat -c '%g' "$project/secrets")
install -o "$owner" -g "$group" -m 0600 "$config/interview-video.env" "$project/secrets/interview-video.env.next"
mv -f "$project/secrets/interview-video.env.next" "$project/secrets/interview-video.env"
echo 'media_stack_ready=1'
echo 'activation_config_prepared=1'
trap - ERR
