"""خلاصهٔ محلی مشاهده‌ها؛ دادهٔ ناموجود با صفر یا تخمین جایگزین نمی‌شود."""

import argparse
import json
import statistics
from pathlib import Path


def distribution(values):
    values = [v for v in values if v is not None]
    if not values:
        return dict(n=0, min=None, median=None, max=None, p95=None)
    ordered = sorted(values)
    return dict(
        n=len(values),
        min=min(values),
        median=statistics.median(values),
        max=max(values),
        p95=statistics.quantiles(ordered, n=100, method="inclusive")[94] if len(values) >= 50 else None,
    )


def summarize(data):
    if not data["same_container_epoch"]:
        raise ValueError("container_epoch_changed_do_not_pool_samples")
    samples = data["samples"]
    page_size = data["page_size"]
    host = {
        k: distribution([(s.get("rates") or {}).get(k) for s in samples])
        for k in [
            "host_busy_percent",
            "host_iowait_percent",
            "host_steal_percent",
            "pswpin_per_second",
            "pswpout_per_second",
            "pgmajfault_per_second",
        ]
    }
    host["mem_available_mib"] = distribution([s["mem_bytes"]["MemAvailable"] / 1048576 for s in samples])
    host["swap_used_mib"] = distribution(
        [(s["mem_bytes"]["SwapTotal"] - s["mem_bytes"]["SwapFree"]) / 1048576 for s in samples]
    )
    for key in ["pswpin", "pswpout"]:
        host[key + "_mib_per_second"] = distribution(
            [
                (s.get("rates") or {}).get(key + "_per_second") * page_size / 1048576
                for s in samples
                if (s.get("rates") or {}).get(key + "_per_second") is not None
            ]
        )
    services = {}
    for name in data["manifest"]:
        memory = [s["services"][name].get("memory.current") for s in samples]
        cpu = []
        throttle = []
        for a, b in zip(samples, samples[1:]):
            elapsed = b["monotonic_s"] - a["monotonic_s"]
            before = a["services"][name].get("cpu.stat") or {}
            after = b["services"][name].get("cpu.stat") or {}
            if elapsed > 0:
                for key, target, factor in [("usage_usec", cpu, 100), ("throttled_usec", throttle, 1)]:
                    if key in before and key in after and after[key] >= before[key]:
                        target.append((after[key] - before[key]) / elapsed / 1000000 * factor)
        services[name] = dict(
            sampled_memory_mib=distribution([x / 1048576 for x in memory if x is not None]),
            cpu_percent_of_one_core=distribution(cpu),
            throttled_seconds_per_second=distribution(throttle),
        )
    before = {(r["sample_id"], r["attempt_id"]): r for r in data["jobs_before"]["rows"]}
    changed = [r for r in data["jobs_after"]["rows"] if before.get((r["sample_id"], r["attempt_id"])) != r]
    return dict(
        duration_seconds=data["duration_seconds"],
        resource_samples=len(samples),
        same_container_epoch=data["same_container_epoch"],
        inference_requests_sent=data["inference_requests_sent"],
        host=host,
        services=services,
        queue_before=data["jobs_before"]["queue"],
        queue_after=data["jobs_after"]["queue"],
        natural_job_rows_changed=len(changed),
        complete_attempt_history_available=False,
        prefill_speed=None,
        generation_speed=None,
        per_job_p95=None,
        collector_read_seconds=distribution([s["collector_read_seconds"] for s in samples]),
        observer_main_process_cpu_seconds=data["observer_cpu_seconds"],
        limitations=data["gaps"]
        + [
            "short_natural_load_window",
            "sampling_can_miss_short_peaks",
            "historical_job_rows_not_assigned_to_current_config_epoch",
            "observer_child_process_cpu_not_in_main_process_counter",
        ],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("input", type=Path)
    args = parser.parse_args()
    data = json.loads(args.input.read_text(encoding="utf8"))
    report = summarize(data)
    args.input.with_name("summary.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    print(
        json.dumps(
            {
                k: report[k]
                for k in [
                    "duration_seconds",
                    "resource_samples",
                    "inference_requests_sent",
                    "natural_job_rows_changed",
                    "queue_before",
                    "queue_after",
                    "host",
                ]
            }
        )
    )
