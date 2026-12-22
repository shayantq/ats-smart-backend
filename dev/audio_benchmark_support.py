"""Local acceptance helpers. Never connect to application databases or production services."""

from contextlib import contextmanager, suppress
from datetime import datetime, timedelta, timezone
import ipaddress
import json
from pathlib import Path
import secrets
import ssl
import subprocess
import threading
from urllib.parse import urlsplit

import numpy as np

from app.audio_analytics.settings import AudioSettings
from app.audio_analytics.storage import ObjectStore

ROOT = Path(__file__).resolve().parents[1]


def report_destination(path: Path) -> Path:
    path = path.resolve()
    if not path.is_relative_to(ROOT / "audio-analytics" / "reports"):
        raise ValueError("report_directory_required")
    if (ROOT / ".git").exists():
        check = subprocess.run(["git", "check-ignore", "--quiet", str(path)], cwd=ROOT, capture_output=True)
        if check.returncode:
            raise ValueError("report_directory_not_ignored")
    return path


def write_report(path: Path, report: dict):
    path = report_destination(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".next")
    temporary.write_text(json.dumps(report, allow_nan=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def loopback_url(url: str) -> bool:
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password or parsed.query or parsed.fragment:
        return False
    try:
        local = ipaddress.ip_address(parsed.hostname or "").is_loopback
    except ValueError:
        local = parsed.hostname == "localhost"
    return local


def cgroup_snapshot() -> dict:
    root = Path("/sys/fs/cgroup")
    result = {}
    for name in ("memory.max", "memory.peak", "memory.events", "cpu.stat", "cpu.max"):
        try:
            text = (root / name).read_text().strip()
            if name in {"memory.events", "cpu.stat"}:
                result[name] = {k: int(v) for k, v in (line.split() for line in text.splitlines())}
            elif name == "cpu.max":
                quota, period = text.split()
                result[name] = {"quota_usec": None if quota == "max" else int(quota), "period_usec": int(period)}
            else:
                result[name] = None if text == "max" else int(text)
        except (OSError, ValueError):
            result[name] = None
    return result


def resource_checks(before: dict, after: dict) -> dict:
    memory = after.get("memory.max")
    peak = after.get("memory.peak")
    cpu = after.get("cpu.max") or {}
    quota, period = cpu.get("quota_usec"), cpu.get("period_usec")
    old_events, new_events = before.get("memory.events"), after.get("memory.events")
    oom = (
        new_events.get("oom_kill", 0) - old_events.get("oom_kill", 0)
        if isinstance(old_events, dict) and isinstance(new_events, dict)
        else None
    )
    observed = all(isinstance(v, int) for v in (memory, peak, quota, period, oom)) and period > 0
    valid = observed and 0 < memory <= 1536 * 1024**2 and 0 < quota <= period and 0 <= peak <= memory and oom == 0
    return {
        "status": "PASS" if valid else "FAIL" if observed else "UNVERIFIED",
        "memory_limit_bytes": memory,
        "memory_peak_bytes": peak,
        "cpu_quota": quota / period if quota is not None and period else None,
        "oom_kill_delta": oom,
    }


def add_noise(samples: np.ndarray, noise: np.ndarray, added_snr_db: float) -> tuple[np.ndarray, dict]:
    if not np.isfinite(added_snr_db) or not -20 <= added_snr_db <= 60:
        raise ValueError("invalid_added_snr")
    if samples.size == 0 or noise.size == 0 or not np.isfinite(samples).all() or not np.isfinite(noise).all():
        raise ValueError("invalid_noise_input")
    power = float(np.mean(samples.astype(np.float64) ** 2))
    repeated = np.resize(noise, samples.shape).astype(np.float32)
    repeated -= np.mean(repeated)
    noise_power = float(np.mean(repeated**2, dtype=np.float64))
    if power <= 1e-12 or noise_power <= 1e-12:
        raise ValueError("silent_noise_reference")
    scale = np.sqrt(power / (noise_power * 10 ** (added_snr_db / 10)))
    added = repeated
    added *= scale
    mixed = samples + added
    gain = min(1.0, 0.98 / max(float(np.max(np.abs(mixed))), 1e-12))
    measured = 10 * np.log10(power / float(np.mean(added**2)))
    mixed *= gain
    return mixed, {
        "added_noise_snr_db": float(measured),
        "common_gain": gain,
        "snr_definition": "input_waveform_power_to_added_noise_power",
        "original_noise_unknown": True,
    }


@contextmanager
def emulated_store(directory: Path):
    """Real localhost TLS HTTP transport; Moto emulates SSE metadata only."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    from moto.moto_server.werkzeug_app import DomainDispatcherApplication, create_backend_app
    from werkzeug.serving import WSGIRequestHandler, make_server

    class QuietHandler(WSGIRequestHandler):
        def log(self, *args, **kwargs):
            pass

    private_key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .sign(private_key, hashes.SHA256())
    )
    cert_path, key_path = directory / "test-ca.pem", directory / "test-key.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        private_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    key_path.chmod(0o600)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(cert_path, key_path)
    server = make_server(
        "127.0.0.1",
        0,
        DomainDispatcherApplication(create_backend_app),
        threaded=True,
        request_handler=QuietHandler,
        ssl_context=tls,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    bucket = "audio-benchmark-" + secrets.token_hex(8)
    settings = AudioSettings(
        _env_file=None,
        AUDIO_ANALYTICS_ENABLED=False,
        INTERVIEW_RECORDING_S3_BUCKET=bucket,
        INTERVIEW_RECORDING_S3_ENDPOINT=f"https://127.0.0.1:{server.server_port}",
        INTERVIEW_RECORDING_S3_ACCESS_KEY=secrets.token_hex(16),
        INTERVIEW_RECORDING_S3_SECRET_KEY=secrets.token_hex(32),
        INTERVIEW_RECORDING_S3_CA_BUNDLE=str(cert_path),
    )
    store = ObjectStore(settings)
    try:
        store.client.create_bucket(Bucket=bucket)
        store.client.put_bucket_encryption(
            Bucket=bucket,
            ServerSideEncryptionConfiguration={
                "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]
            },
        )
        store.check_private()
        yield store
    finally:
        # Only the unique bucket created by this invocation is enumerated.
        with suppress(Exception):
            objects = store.client.list_objects_v2(Bucket=bucket).get("Contents", [])
            for item in objects:
                store.client.delete_object(Bucket=bucket, Key=item["Key"])
            store.client.delete_bucket(Bucket=bucket)
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def configured_store(settings_file: Path, allow_remote: bool = False) -> ObjectStore:
    settings = AudioSettings(_env_file=settings_file, AUDIO_ANALYTICS_ENABLED=False)
    endpoint = settings.INTERVIEW_RECORDING_S3_ENDPOINT
    if not endpoint or (not allow_remote and not loopback_url(endpoint)):
        raise ValueError("explicit_local_s3_endpoint_required")
    store = ObjectStore(settings)
    store.check_private()
    return store
