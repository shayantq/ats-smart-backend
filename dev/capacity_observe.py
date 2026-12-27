"""مشاهدهٔ محدود سرور: بدون inference، تغییر تنظیمات، نوشتن فایل روی سرور یا چاپ متن کارجو."""

import argparse
import json
import os
import subprocess
import time
from pathlib import Path


def command(args, code=None):
    return subprocess.check_output(args, input=code, text=True, timeout=20, stderr=subprocess.DEVNULL)


def counters(path):
    try:
        return {
            line.split()[0]: int(line.split()[1])
            for line in Path(path).read_text().splitlines()
            if len(line.split()) == 2 and line.split()[1].isdigit()
        }
    except (OSError, ValueError):
        return None


def delta_rates(previous, current):
    elapsed = current["monotonic_s"] - previous["monotonic_s"]
    if elapsed <= 0:
        return {}
    result = {}
    for key in ["pswpin", "pswpout", "pgmajfault"]:
        a = (previous.get("vmstat") or {}).get(key)
        b = (current.get("vmstat") or {}).get(key)
        result[key + "_per_second"] = (b - a) / elapsed if a is not None and b is not None and b >= a else None
    cpu_a = previous.get("host_cpu") or []
    cpu_b = current.get("host_cpu") or []
    diffs = [b - a for a, b in zip(cpu_a[:8], cpu_b[:8])]
    if len(diffs) == 8 and min(diffs) >= 0 and sum(diffs) > 0:
        result["host_iowait_percent"] = 100 * diffs[4] / sum(diffs)
        result["host_steal_percent"] = 100 * diffs[7] / sum(diffs)
        result["host_busy_percent"] = 100 * (sum(diffs) - diffs[3] - diffs[4]) / sum(diffs)
    return result


def process_info(pid):
    try:
        values = counters(f"/proc/{pid}/status") or {}
        # status دارای واحد kB است و counters عمومی آن را نمی‌خواند.
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            parts = line.split()
            if parts[0] in ["VmHWM:", "RssAnon:", "RssFile:", "VmRSS:", "VmSwap:"]:
                values[parts[0].rstrip(":")] = int(parts[1]) * 1024
        return {k: values.get(k) for k in ["VmHWM", "RssAnon", "RssFile", "VmRSS", "VmSwap"]}
    except (OSError, ValueError):
        return None


def read_sample(containers):
    started = time.monotonic()
    mem = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        parts = line.split()
        if parts[0] in ["MemTotal:", "MemAvailable:", "Cached:", "SwapTotal:", "SwapFree:"]:
            mem[parts[0].rstrip(":")] = int(parts[1]) * 1024
    sample = dict(
        monotonic_s=started,
        mem_bytes=mem,
        vmstat=counters("/proc/vmstat"),
        host_cpu=list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:])),
        services={},
    )
    for name, item in containers.items():
        base = Path(item["cgroup"]) if item.get("cgroup") else None
        row = dict(process=process_info(item["pid"]))
        if base:
            for filename in ["cpu.stat", "memory.events", "memory.stat"]:
                v = counters(base / filename)
                if filename == "memory.stat" and v:
                    v = {k: v.get(k) for k in ["anon", "file", "pgmajfault", "pgfault"]}
                row[filename] = v
            for filename in ["memory.current", "memory.peak", "memory.swap.current"]:
                try:
                    row[filename] = int((base / filename).read_text())
                except (OSError, ValueError):
                    row[filename] = None
        sample["services"][name] = row
    sample["psi"] = {}
    for resource in ["cpu", "memory", "io"]:
        try:
            sample["psi"][resource] = Path("/proc/pressure/" + resource).read_text().strip()
        except OSError:
            sample["psi"][resource] = None
    sample["collector_read_seconds"] = time.monotonic() - started
    return sample


JOB_CODE = """
import asyncio, json, hmac, hashlib, math
from sqlalchemy import select, cast, Float
from app.db.session import worker_session_factory
from app.models import Resume
from app.core.config import settings
from redis import Redis
from rq import Queue
from rq.registry import StartedJobRegistry, ScheduledJobRegistry, FailedJobRegistry
from rq.worker import Worker

key = hmac.new(settings.PII_BLIND_INDEX_KEY.encode(), b"ats-capacity-observation-v1", hashlib.sha256).digest()


def pseudo(label, value):
    return hmac.new(key, (label + ":" + str(value)).encode(), hashlib.sha256).hexdigest()[:24]


allowed = [
    "file_loading_ms",
    "extraction_ms",
    "parsing_ms",
    "model_request_ms",
    "database_commit_ms",
    "input_tokens",
    "output_tokens",
    "context_limit",
    "output_limit",
    "prompt_tokens",
    "output_reserved",
    "over_by",
    "preflight_gateway_mismatch",
    "exact_count_failed",
    "engine_prompt_ms",
    "engine_predicted_ms",
    "engine_request_ms",
    "prompt_tokenization_ms",
    "response_validation_ms",
]


async def run():
    async with worker_session_factory() as factory:
        async with factory() as db:
            rows = (
                await db.execute(
                    select(Resume.id, Resume.tenant_id, Resume.processing_state)
                    .where(Resume.processing_state.is_not(None))
                    .order_by(cast(Resume.processing_state["updated_at"].astext, Float).desc())
                    .limit(50)
                )
            ).all()
            out = []
            for rid, tenant, s in rows:
                metrics = {
                    k: v
                    for k, v in (s.get("metrics") or {}).items()
                    if k in allowed
                    and isinstance(v, (int, float))
                    and not isinstance(v, bool)
                    and math.isfinite(v)
                    and v >= 0
                }
                out.append(
                    dict(
                        sample_id=pseudo("sample", str(tenant) + ":" + str(rid)),
                        attempt_id=pseudo("attempt", s.get("attempt_id")),
                        status=s.get("status"),
                        stage=s.get("stage"),
                        attempt=s.get("attempt"),
                        error_code=s.get("error_code"),
                        updated_at=s.get("updated_at"),
                        metrics=metrics,
                        parser_version=s.get("parser_version"),
                        analysis_version=s.get("analysis_version"),
                    )
                )
    c = Redis.from_url(settings.REDIS_URL)
    q = Queue("resumes", connection=c)
    print(
        json.dumps(
            dict(
                rows=out,
                pipeline=settings.RESUME_PIPELINE,
                worker_timeout_seconds=settings.MODEL_INFERENCE_TIMEOUT_SECONDS,
                queue=dict(
                    waiting=q.count,
                    started=StartedJobRegistry("resumes", connection=c).count,
                    scheduled=ScheduledJobRegistry("resumes", connection=c).count,
                    failed=FailedJobRegistry("resumes", connection=c).count,
                ),
                workers=[str(w.get_state()) for w in Worker.all(connection=c)],
            )
        )
    )


asyncio.run(run())
"""


CONFIG_CODE = """
import json, os, hashlib, inspect, importlib.metadata
from pathlib import Path
from inference.service import Engine
from app.model_inference.contract import chat_prompt, AnalyzeResponse

out = {
    k: os.getenv(k)
    for k in [
        "INFERENCE_CONTEXT",
        "INFERENCE_MAX_OUTPUT",
        "INFERENCE_TIMEOUT",
        "INFERENCE_PARALLEL",
        "INFERENCE_WAITING",
        "INFERENCE_ENGINE",
    ]
}
out["prompt_function_sha256"] = hashlib.sha256(inspect.getsource(chat_prompt).encode()).hexdigest()
out["gateway_constructor_sha256"] = hashlib.sha256(inspect.getsource(Engine.__init__).encode()).hexdigest()
out["schema_sha256"] = hashlib.sha256(
    json.dumps(AnalyzeResponse.model_json_schema(), sort_keys=True).encode()
).hexdigest()
out["versions"] = {k: importlib.metadata.version(k) for k in ["tokenizers", "pydantic", "httpx"]}
for key in ["INFERENCE_TOKENIZER", "INFERENCE_GRAMMAR_FILE"]:
    p = Path(os.environ[key]) if os.getenv(key) else None
    out[key + "_sha256"] = hashlib.sha256(p.read_bytes()).hexdigest() if p and p.stat().st_size <= 16000000 else None
out["effective_context"] = int(os.getenv("INFERENCE_CONTEXT", "2048"))
out["effective_output_limit"] = int(os.getenv("INFERENCE_MAX_OUTPUT", "640"))
print(json.dumps(out))
"""


def inventory():
    ids = command(["docker", "ps", "-q"]).split()
    data = json.loads(command(["docker", "inspect", *ids]))
    wanted = [d for d in data if d["Name"].startswith(("/ats-", "/logitrack-"))]
    result = {}
    for d in wanted:
        pid = d["State"]["Pid"]
        cg = None
        for line in Path(f"/proc/{pid}/cgroup").read_text().splitlines():
            if line.startswith("0::"):
                cg = "/sys/fs/cgroup" + line[3:]
        args = d["Args"]
        keys = [
            "--threads",
            "--threads-batch",
            "--ctx-size",
            "--n-predict",
            "--parallel",
            "--batch-size",
            "--ubatch-size",
        ]
        result[d["Name"].lstrip("/")] = dict(
            id=d["Id"],
            image=d["Image"],
            image_reference=d["Config"]["Image"],
            pid=pid,
            cgroup=cg,
            started_at=d["State"]["StartedAt"],
            restart_count=d["RestartCount"],
            memory_limit_bytes=d["HostConfig"]["Memory"],
            cpu_limit=d["HostConfig"]["NanoCpus"] / 1e9,
            engine_arguments={k: args[args.index(k) + 1] for k in keys if k in args},
        )
    return result


def complete_observation(seconds):
    import collections
    import re
    import statistics
    import threading

    def stats(values):
        values = sorted(v for v in values if v is not None)
        return dict(
            n=len(values),
            min=min(values) if values else None,
            median=statistics.median(values) if values else None,
            max=max(values) if values else None,
            p95=statistics.quantiles(values, n=100, method="inclusive")[94] if len(values) >= 50 else None,
        )

    containers = inventory()
    engine = next(n for n in containers if n.endswith("ats-engine-1"))
    gateway = next(n for n in containers if "ats-inference-api" in n)
    worker = "ats-smart-worker-1"
    initial = read_sample(containers)
    roles = {"engine": engine, "gateway": gateway, "worker": worker}
    cumulative = {
        role: dict(
            timestamp=time.time(),
            started_at=containers[name]["started_at"],
            image_id=containers[name]["image"],
            restart_count=containers[name]["restart_count"],
            process=initial["services"][name]["process"],
            counters={
                k: initial["services"][name].get(k)
                for k in ["memory.peak", "memory.current", "memory.events", "cpu.stat", "memory.stat"]
            },
            peak_scope="peak since process/cgroup start, not tied to a specific job",
        )
        for role, name in roles.items()
    }

    pattern = re.compile(
        r"^\s*(?:slot\s+print_timings?:\s*(?:id\s+\d+\s*\|\s*task\s+\d+\s*\|\s*)?"
        r"|llama_print_timings:\s*|common_perf_print:\s*|llama_perf_context_print:\s*)"
        r"(?P<kind>prompt eval time|eval time|total time)\s*=\s*"
        r"(?P<ms>\d+(?:\.\d+)?)\s*ms\s*/\s*(?P<tokens>\d+)\s*tokens?"
        r"(?:\s*\(\s*\d+(?:\.\d+)?\s*ms per token,\s*"
        r"\d+(?:\.\d+)?\s*tokens per second\s*\))?\s*$"
    )
    assert pattern.fullmatch(
        "slot print_timing: id 0 | task 1 | eval time = 100 ms / 2 tokens " "(50 ms per token, 20 tokens per second)"
    )

    def logs(name, parse):
        started = containers[name]["started_at"]
        needles = (
            ["prompt eval time", "eval time =", "total time ="]
            if parse
            else ["context_limit_exceeded", "engine_deadline_exceeded"]
        )
        counts = {k: 0 for k in needles}
        recent = collections.deque(maxlen=500)
        proc = subprocess.Popen(
            ["docker", "logs", "--timestamps", "--since", started, name],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
        )
        timer = threading.Timer(30, proc.kill)
        timer.start()
        seen = 0
        first = None
        last = None
        rejected = 0
        try:
            for line in proc.stdout:
                seen += 1
                if seen > 100000:
                    proc.kill()
                    break
                for k in needles:
                    counts[k] += int(k in line)
                if not parse or not any(k in line for k in needles):
                    continue
                timestamp, sep, body = line.strip().partition(" ")
                if not sep or not re.fullmatch(r"\d{4}-\d\d-\d\dT[0-9:.]+Z", timestamp):
                    rejected += 1
                    continue
                match = pattern.fullmatch(body)
                if not match:
                    rejected += 1
                    continue
                value = dict(
                    timestamp=timestamp, kind=match["kind"], ms=float(match["ms"]), tokens=int(match["tokens"])
                )
                recent.append(value)
                first = first or timestamp
                last = timestamp
            proc.wait(timeout=3)
        finally:
            timer.cancel()
            proc.stdout.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        output = dict(
            counts=counts,
            strict_matches_retained=len(recent),
            discarded_nonmatching_timing_lines=rejected,
            since_started_at=started,
            matched_time_range=[first, last],
            rotation_may_have_removed_entries=True,
            scan_complete=proc.returncode == 0 and seen <= 100000,
            retained_match_cap=500,
            regex_self_test=True,
            real_format_confirmed=bool(recent) if parse else None,
        )
        if parse:
            for phase, label in [("prompt eval time", "prefill"), ("eval time", "generation"), ("total time", "total")]:
                selected = [r for r in recent if r["kind"] == phase]
                output[label] = dict(
                    tokens=stats([r["tokens"] for r in selected]),
                    seconds=stats([r["ms"] / 1000 for r in selected]),
                    tokens_per_second=stats([r["tokens"] * 1000 / r["ms"] for r in selected if r["ms"] > 0]),
                )
            output["parsed_records"] = list(recent)
        return output

    engine_logs = logs(engine, True)
    gateway_logs = logs(gateway, False)
    history_code = (
        JOB_CODE[: JOB_CODE.index("async def run():")]
        + """
from sqlalchemy import text
async def run():
 async with worker_session_factory() as factory:
  async with factory() as db:
   await db.execute(text('SET TRANSACTION READ ONLY'))
   query=select(Resume.id,Resume.tenant_id,Resume.processing_state).where(
       Resume.processing_state['status'].astext=='succeeded').order_by(
       cast(Resume.processing_state['updated_at'].astext,Float).desc()).limit(200)
   rows=(await db.execute(query)).all()
   output=[]
   for rid,tenant,s in rows:
    metrics={k:v for k,v in (s.get('metrics') or {}).items() if k in allowed
             and isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v) and v>=0}
    output.append(dict(sample_id=pseudo('sample',str(tenant)+':'+str(rid)),
        status=s.get('status'),stage=s.get('stage'),timestamp=s.get('updated_at'),metrics=metrics))
   print(json.dumps(output))
asyncio.run(run())
"""
    )
    historical = json.loads(command(["docker", "exec", "-i", worker, "python", "-"], history_code))
    metric_keys = sorted({k for r in historical for k in r["metrics"]})
    history = dict(
        label="historical, epoch not attributable to the current model/grammar",
        n=len(historical),
        metrics={k: stats([r["metrics"].get(k) for r in historical]) for k in metric_keys},
        historical_total_time=None,
        total_time_reason="no complete total-job-time field",
        rows=historical,
    )
    print(
        json.dumps(dict(event="progress", stage="counters_logs_history_done", successful_rows=len(historical))),
        flush=True,
    )

    windows = []
    active = []
    last_busy = None
    consecutive = 0
    stop = None
    counts = {"memory": 0, "swap": 0, "psi": 0}
    previous_cpu = counters(Path(containers[engine]["cgroup"]) / "cpu.stat") or {}
    start = time.monotonic()
    previous_time = start
    previous_sample = initial
    own_cpu = time.process_time()
    previous_vm = initial["vmstat"] or {}
    previous_vm_time = start
    idle_reads = 0
    initial_oom = {n: (r.get("memory.events") or {}).get("oom_kill") for n, r in initial["services"].items()}

    def close_window():
        if not active:
            return
        rates = [s.get("rates") or {} for s in active]
        row = dict(
            duration_seconds=active[-1]["monotonic_s"] - active[0]["monotonic_s"],
            samples=len(active),
            engine_memory_bytes=stats([s["services"][engine].get("memory.current") for s in active]),
            rss_anon_bytes=stats([(s["services"][engine].get("process") or {}).get("RssAnon") for s in active]),
            rss_file_bytes=stats([(s["services"][engine].get("process") or {}).get("RssFile") for s in active]),
            host_rates={
                k: stats([r.get(k) for r in rates])
                for k in [
                    "pswpin_per_second",
                    "pswpout_per_second",
                    "pgmajfault_per_second",
                    "host_steal_percent",
                    "host_iowait_percent",
                ]
            },
            psi=[s.get("psi") for s in active],
            other_service_cpu={},
            engine_cpu_stat_deltas={},
            observed_engine_activity=True,
            confirmed_inference_job=None,
        )
        for name in containers:
            elapsed = row["duration_seconds"]
            a = active[0]["services"][name].get("cpu.stat") or {}
            b = active[-1]["services"][name].get("cpu.stat") or {}
            if elapsed > 0 and "usage_usec" in a and "usage_usec" in b:
                row["other_service_cpu"][name] = max(0, b["usage_usec"] - a["usage_usec"]) / elapsed / 10000
        for k in ["usage_usec", "throttled_usec", "nr_throttled"]:
            a = active[0]["services"][engine].get("cpu.stat") or {}
            b = active[-1]["services"][engine].get("cpu.stat") or {}
            row["engine_cpu_stat_deltas"][k] = b[k] - a[k] if k in a and k in b and b[k] >= a[k] else None
        windows.append(row)
        active.clear()

    while time.monotonic() - start < seconds:
        time.sleep(min(1 if active else 10, max(0, seconds - (time.monotonic() - start))))
        now = time.monotonic()
        cpu = counters(Path(containers[engine]["cgroup"]) / "cpu.stat") or {}
        usage = (cpu.get("usage_usec", 0) - previous_cpu.get("usage_usec", 0)) / (now - previous_time) / 10000
        previous_cpu = cpu
        previous_time = now
        consecutive = consecutive + 1 if usage > 50 else 0
        if usage > 50:
            last_busy = now
        # بررسی ایمنی سبک حتی در idle؛ نمونهٔ کامل فقط هنگام فعالیت موتور است.
        mem = Path("/proc/meminfo").read_text()
        available = re.search(r"^MemAvailable:\s+(\d+)", mem, re.M)
        counts["memory"] = counts["memory"] + 1 if available and int(available[1]) < 600 * 1024 else 0
        vm = counters("/proc/vmstat") or {}
        swap_rate = None
        if "pswpout" in vm and "pswpout" in previous_vm and vm["pswpout"] >= previous_vm["pswpout"]:
            swap_rate = (vm["pswpout"] - previous_vm["pswpout"]) * os.sysconf("SC_PAGE_SIZE") / (now - previous_vm_time)
        previous_vm = vm
        previous_vm_time = now
        counts["swap"] = counts["swap"] + 1 if swap_rate is not None and swap_rate > 1048576 else 0
        try:
            psi = Path("/proc/pressure/memory").read_text()
            full = re.search(r"^full avg10=([\d.]+)", psi, re.M)
        except OSError:
            full = None
        counts["psi"] = counts["psi"] + 1 if full and float(full[1]) > 5 else 0
        for name, item in containers.items():
            events = counters(Path(item["cgroup"]) / "memory.events") if item.get("cgroup") else None
            if events and initial_oom[name] is not None and events.get("oom_kill", 0) > initial_oom[name]:
                stop = "oom_kill_increase"
        if max(counts.values()) >= 2:
            stop = next(k for k, v in counts.items() if v >= 2)
        if now - start >= 10 and (time.process_time() - own_cpu) / (now - start) > 0.01:
            stop = "observer_main_cpu_above_1_percent"
        if stop:
            break
        if consecutive >= 2 or active:
            sample = read_sample(containers)
            sample["rates"] = delta_rates(previous_sample, sample) if active else {}
            previous_sample = sample
            active.append(sample)
            if len(active) > 3601:
                stop = "sample_cap"
                break
            if last_busy is not None and now - last_busy >= 30:
                close_window()
                consecutive = 0
        else:
            idle_reads += 1
    close_window()
    watch = dict(
        requested_max_seconds=seconds,
        duration_seconds=time.monotonic() - start,
        idle_reads=idle_reads,
        windows=windows,
        stop_reason=stop,
        thresholds_initial=dict(
            mem_available_mib=600,
            swapout_mib_per_second=1,
            memory_psi_full_avg10=5,
            consecutive_samples=2,
            observer_main_cpu_percent=1,
        ),
        idle_safety_counters_checked=True,
        inference_requests_sent=0,
    )
    gaps = [
        "prompt token counts and prefill/generation split in job metrics: needs code change",
        "separate OCR time",
        "gateway wait",
        "upload-to-enqueue time",
        "effect on LogiTrack latency",
        "controlled benchmark: needs explicit approval",
        "exact llama.cpp build / weight hash",
        "historical states are not complete attempt histories",
        "no complete historical total-job-time field",
        "observer child process CPU not included",
        "log rotation can remove old timings",
    ]
    if not engine_logs["strict_matches_retained"]:
        gaps.append("no verified timing lines in retained engine logs")
    print(
        json.dumps(
            dict(
                event="final",
                version="capacity-complete-v1",
                timestamp=time.time(),
                cumulative=cumulative,
                engine_logs=engine_logs,
                gateway_logs=gateway_logs,
                historical=history,
                watch=watch,
                label=(
                    "Complete with limitation: behavior under load estimated from logs and cumulative counters, "
                    "not measured live"
                ),
                gaps=gaps,
            )
        ),
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=int, default=300)
    parser.add_argument("--interval", type=int, default=15)
    parser.add_argument("--stream", action="store_true")
    parser.add_argument("--complete", action="store_true")
    parser.add_argument("--watch-seconds", type=int, default=600)
    args = parser.parse_args()
    if args.complete:
        if not 30 <= args.watch_seconds <= 3600:
            parser.error("watch limit exceeded")
        complete_observation(args.watch_seconds)
        return
    if not 15 <= args.interval <= 60 or not 30 <= args.seconds <= 600:
        parser.error("observation bounds exceeded")
    manifest = inventory()
    gateway = next(k for k in manifest if "ats-inference-api" in k)
    worker = next(k for k in manifest if k == "ats-smart-worker-1")
    config = json.loads(command(["docker", "exec", "-i", gateway, "python", "-"], CONFIG_CODE))
    before = json.loads(command(["docker", "exec", "-i", worker, "python", "-"], JOB_CODE))
    if args.stream:
        print(
            json.dumps(dict(event="inventory", manifest=manifest, gateway_config=config, jobs_before=before)),
            flush=True,
        )
    samples = []
    stopped = None
    start = time.monotonic()
    observer_cpu = time.process_time()
    while True:
        sample = read_sample(manifest)
        if samples:
            sample["rates"] = delta_rates(samples[-1], sample)
        samples.append(sample)
        if args.stream:
            print(json.dumps(dict(event="sample", sample=sample)), flush=True)
        # افت شمارنده یا تعویض epoch جمع نمی‌شود؛ OOM مشاهده‌شده پایان فوری است.
        if len(samples) > 1:
            for name, row in sample["services"].items():
                old = samples[0]["services"][name].get("memory.events") or {}
                if (row.get("memory.events") or {}).get("oom_kill", 0) > old.get("oom_kill", 0):
                    stopped = "observed_oom_kill"
        if stopped or time.monotonic() - start >= args.seconds:
            break
        time.sleep(min(args.interval, max(0, args.seconds - (time.monotonic() - start))))
    after = json.loads(command(["docker", "exec", "-i", worker, "python", "-"], JOB_CODE))
    ending = inventory()
    same_epoch = {k: v["id"] for k, v in manifest.items()} == {k: v["id"] for k, v in ending.items()}
    print(
        json.dumps(
            dict(
                event="final",
                version="capacity-observation-v1",
                utc_finished=time.time(),
                duration_seconds=time.monotonic() - start,
                interval_seconds=args.interval,
                read_only=True,
                inference_requests_sent=0,
                stopped_reason=stopped,
                same_container_epoch=same_epoch,
                manifest=manifest,
                gateway_config=config,
                jobs_before=before,
                jobs_after=after,
                samples=samples,
                observer_cpu_seconds=time.process_time() - observer_cpu,
                page_size=os.sysconf("SC_PAGE_SIZE"),
                gaps=[
                    "no_per_attempt_history_in_processing_state",
                    "no_new_prefill_or_generation_timings",
                    "no_guaranteed_cold_state",
                    "model_weight_hash_not_recomputed",
                    "sampled_memory_max_is_not_exact_per_job_peak",
                    "no_one_second_pre_job_ring_buffer",
                    "no_new_logitrack_latency_probe",
                    "retention_not_automatically_enforced",
                ],
            )
        )
    )


if __name__ == "__main__":
    main()
