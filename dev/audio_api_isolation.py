"""Read-only local API sampling and overlap-checked p95 comparison."""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import ssl
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from dev.audio_benchmark_support import loopback_url, write_report


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def percentile95(values: list[float]) -> float | None:
    return sorted(values)[math.ceil(len(values) * 0.95) - 1] if values else None


def percentile99(values: list[float]) -> float | None:
    return sorted(values)[math.ceil(len(values) * 0.99) - 1] if values else None


def collect(
    urls: list[str],
    output: Path,
    samples: int = 100,
    interval: float = 0.25,
    timeout: float = 2.0,
    max_seconds: float = 120,
    auth_env: str | None = None,
    ca_file: str | None = None,
) -> dict:
    if not urls or len(urls) > 10 or any(not loopback_url(u) for u in urls):
        raise ValueError("local_read_only_api_urls_required")
    if not 1 <= samples <= 10000 or not 0 <= interval <= 5 or not 0.1 <= timeout <= 10 or max_seconds <= 0:
        raise ValueError("invalid_probe_bounds")
    secret = os.environ.get(auth_env, "") if auth_env else ""
    if auth_env and not secret:
        raise ValueError("api_test_token_missing")
    context = ssl.create_default_context(cafile=ca_file)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        NoRedirect(),
        urllib.request.HTTPSHandler(context=context),
    )
    headers = {"Accept": "application/json"}
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
    report = {
        "version": 1,
        "authenticated": bool(secret),
        "requested_samples_per_endpoint": samples,
        "core_endpoints_included": any(
            urlsplit(u).path.rstrip("/") not in {"/health", "/healthz", "/api/v1/health"} for u in urls
        ),
        "endpoint_fingerprints": [hashlib.sha256(u.encode()).hexdigest() for u in urls],
        "endpoints": [[] for _ in urls],
    }
    deadline = time.monotonic() + max_seconds
    for _ in range(samples):
        for index, url in enumerate(urls):
            if time.monotonic() >= deadline:
                report["status"] = "incomplete_deadline"
                write_report(output, report)
                return report
            start_unix, tick = time.time(), time.perf_counter()
            status = 0
            try:
                # Only open and close the response. Candidate data is never read or logged.
                with opener.open(
                    urllib.request.Request(url, headers=headers, method="GET"),
                    timeout=min(timeout, max(0.1, deadline - time.monotonic())),
                ) as response:
                    status = response.status
            except urllib.error.HTTPError as error:
                status = error.code
                error.close()
            except (OSError, ValueError):
                pass
            report["endpoints"][index].append(
                {
                    "started_at_unix": start_unix,
                    "finished_at_unix": time.time(),
                    "latency_ms": (time.perf_counter() - tick) * 1000,
                    "http_status": status,
                }
            )
        if interval:
            time.sleep(min(interval, max(0, deadline - time.monotonic())))
    report["status"] = "completed"
    write_report(output, report)
    return report


def compare(
    baseline: dict,
    during: dict,
    job_report: dict,
    min_samples: int,
    max_increase_ms: float,
    max_ratio: float | None = None,
    run_index: int = 0,
    max_p99_increase_ms: float | None = None,
    max_p99_ratio: float | None = None,
) -> dict:
    if min_samples < 1 or not math.isfinite(max_increase_ms) or max_increase_ms < 0:
        raise ValueError("explicit_latency_budget_required")
    if max_ratio is not None and (not math.isfinite(max_ratio) or max_ratio < 1):
        raise ValueError("invalid_ratio_budget")
    if max_p99_increase_ms is not None and (not math.isfinite(max_p99_increase_ms) or max_p99_increase_ms < 0):
        raise ValueError("invalid_p99_budget")
    if max_p99_ratio is not None and (
        max_p99_increase_ms is None or not math.isfinite(max_p99_ratio) or max_p99_ratio < 1
    ):
        raise ValueError("invalid_p99_ratio_budget")
    if (
        baseline["endpoint_fingerprints"] != during["endpoint_fingerprints"]
        or baseline["authenticated"] != during["authenticated"]
    ):
        raise ValueError("probe_context_mismatch")
    expected = len(baseline["endpoint_fingerprints"])
    if not expected or len(baseline["endpoints"]) != expected or len(during["endpoints"]) != expected:
        raise ValueError("probe_endpoint_count_mismatch")
    if not 0 <= run_index < len(job_report["runs"]):
        raise ValueError("invalid_job_run")
    run = job_report["runs"][run_index]
    job_start, job_end = run["started_at_unix"], run["finished_at_unix"]
    if job_end <= job_start:
        raise ValueError("invalid_job_timeline")
    endpoints = []
    for original, concurrent in zip(baseline["endpoints"], during["endpoints"]):
        for sample in original + concurrent:
            values = [sample["started_at_unix"], sample["finished_at_unix"], sample["latency_ms"]]
            if any(not isinstance(v, (int, float)) or not math.isfinite(v) for v in values):
                raise ValueError("invalid_probe_sample")
            if sample["finished_at_unix"] < sample["started_at_unix"] or sample["latency_ms"] < 0:
                raise ValueError("invalid_probe_sample")
        before = [s for s in original if s["finished_at_unix"] <= job_start]
        overlap = [s for s in concurrent if job_start <= s["started_at_unix"] and s["finished_at_unix"] <= job_end]
        a = [s["latency_ms"] for s in before if 200 <= s["http_status"] < 300]
        b = [s["latency_ms"] for s in overlap if 200 <= s["http_status"] < 300]
        p95a, p95b = percentile95(a), percentile95(b)
        p99a, p99b = percentile99(a), percentile99(b)
        errors = sum(not 200 <= s["http_status"] < 300 for s in before + overlap)
        sufficient = len(a) >= min_samples and len(b) >= min_samples
        delta = p95b - p95a if p95a is not None and p95b is not None else None
        ratio = p95b / p95a if p95a and p95b is not None else None
        accepted = (
            sufficient
            and errors == 0
            and delta is not None
            and delta <= max_increase_ms
            and (max_ratio is None or ratio is not None and ratio <= max_ratio)
        )
        delta99 = p99b - p99a if p99a is not None and p99b is not None else None
        ratio99 = p99b / p99a if p99a and p99b is not None else None
        accepted99 = (
            (
                sufficient
                and errors == 0
                and delta99 is not None
                and delta99 <= max_p99_increase_ms
                and (max_p99_ratio is None or ratio99 is not None and ratio99 <= max_p99_ratio)
            )
            if max_p99_increase_ms is not None
            else None
        )
        endpoints.append(
            {
                "baseline_samples": len(a),
                "during_job_samples": len(b),
                "http_errors": errors,
                "baseline_p95_ms": p95a,
                "during_p95_ms": p95b,
                "increase_ms": delta,
                "ratio": ratio,
                "passed": bool(accepted),
                "baseline_p99_ms": p99a,
                "during_p99_ms": p99b,
                "increase_p99_ms": delta99,
                "p99_ratio": ratio99,
                "p99_passed": accepted99,
            }
        )
    core_routes = baseline.get("core_endpoints_included", False) and during.get("core_endpoints_included", False)
    valid_job = job_report.get("status") == "completed" and run["duration_is_30min"] and core_routes
    passed95 = bool(valid_job and endpoints and all(e["passed"] for e in endpoints))
    passed99 = (
        bool(valid_job and endpoints and all(e["p99_passed"] for e in endpoints))
        if max_p99_increase_ms is not None
        else None
    )
    return {
        "version": 2,
        "api_isolation_passed": passed95 and passed99 is True,
        "p95_isolation_passed": passed95,
        "p99_isolation_passed": passed99,
        "p99_budget_status": "configured" if max_p99_increase_ms is not None else "UNVERIFIED_budget_not_configured",
        "job_is_30min": run["duration_is_30min"],
        "job_runtime_under_180_sec": run["under_180_sec"],
        "core_endpoints_included": core_routes,
        "job_run_index": run_index,
        "max_increase_ms": max_increase_ms,
        "max_ratio": max_ratio,
        "max_p99_increase_ms": max_p99_increase_ms,
        "max_p99_ratio": max_p99_ratio,
        "minimum_samples": min_samples,
        "overlap_verified": all(e["during_job_samples"] >= min_samples for e in endpoints),
        "endpoints": endpoints,
        "scope": "provided_read_only_endpoints_same_auth_context",
    }


def read_numeric_report(path: Path) -> dict:
    if path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("report_too_large")
    return json.loads(path.read_bytes())


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="action", required=True)
    sample = commands.add_parser("collect")
    sample.add_argument("--url", action="append", required=True)
    sample.add_argument("--output", type=Path, required=True)
    sample.add_argument("--samples", type=int, default=100)
    sample.add_argument("--interval", type=float, default=0.25)
    sample.add_argument("--timeout", type=float, default=2)
    sample.add_argument("--max-seconds", type=float, default=120)
    sample.add_argument("--auth-env")
    sample.add_argument("--ca-file")
    analysis = commands.add_parser("compare")
    for name in ("baseline", "during", "job-report", "output"):
        analysis.add_argument("--" + name, type=Path, required=True)
    analysis.add_argument("--min-samples", type=int, default=100)
    analysis.add_argument("--max-increase-ms", type=float, required=True)
    analysis.add_argument("--max-ratio", type=float)
    analysis.add_argument("--max-p99-increase-ms", type=float)
    analysis.add_argument("--max-p99-ratio", type=float)
    analysis.add_argument("--run-index", type=int, default=0)
    args = parser.parse_args()
    try:
        if args.action == "collect":
            result = collect(
                args.url,
                args.output,
                args.samples,
                args.interval,
                args.timeout,
                args.max_seconds,
                args.auth_env,
                args.ca_file,
            )
            print(json.dumps({"status": result["status"], "samples": [len(e) for e in result["endpoints"]]}))
            if result["status"] != "completed":
                raise SystemExit(2)
        else:
            result = compare(
                read_numeric_report(args.baseline),
                read_numeric_report(args.during),
                read_numeric_report(args.job_report),
                args.min_samples,
                args.max_increase_ms,
                args.max_ratio,
                args.run_index,
                args.max_p99_increase_ms,
                args.max_p99_ratio,
            )
            write_report(args.output, result)
            print(json.dumps(result, allow_nan=False))
            if not result["api_isolation_passed"]:
                raise SystemExit(1)
    except Exception as error:
        print(json.dumps({"probe_failed": type(error).__name__}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
