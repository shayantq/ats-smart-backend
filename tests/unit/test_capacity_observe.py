"""صحت نرخ‌ها با دادهٔ ساختگی؛ هیچ اتصال سروری در تست وجود ندارد."""

import ast
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "capacity_observe", Path(__file__).resolve().parents[2] / "dev/capacity_observe.py"
)
assert spec and spec.loader
observer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(observer)


def test_counter_deltas_use_elapsed_time_and_cpu_total_without_guest_double_count():
    a = dict(
        monotonic_s=10, vmstat=dict(pswpin=100, pswpout=50, pgmajfault=4), host_cpu=[100, 0, 20, 100, 10, 0, 0, 5, 8, 0]
    )
    b = dict(
        monotonic_s=12,
        vmstat=dict(pswpin=104, pswpout=52, pgmajfault=4),
        host_cpu=[110, 0, 20, 120, 15, 0, 0, 10, 10, 0],
    )
    result = observer.delta_rates(a, b)
    assert result["pswpin_per_second"] == 2
    assert result["pswpout_per_second"] == 1
    assert result["host_steal_percent"] == 12.5
    assert result["host_busy_percent"] == 37.5


def test_reset_or_missing_counters_do_not_become_negative_rates():
    a = dict(monotonic_s=10, vmstat=dict(pswpin=100))
    b = dict(monotonic_s=11, vmstat=dict(pswpin=1))
    result = observer.delta_rates(a, b)
    assert result["pswpin_per_second"] is None and result["pswpout_per_second"] is None
    assert observer.delta_rates(a, a) == {}


def test_counter_reader_tolerates_missing_optional_cgroup_file(tmp_path):
    assert observer.counters(tmp_path / "absent") is None
    p = tmp_path / "cpu.stat"
    p.write_text("usage_usec 100\nnr_throttled 2\n", encoding="utf8")
    assert observer.counters(p) == dict(usage_usec=100, nr_throttled=2)


def test_resource_summary_does_not_publish_p95_for_small_samples():
    path = Path(__file__).resolve().parents[2] / "dev/capacity_report.py"
    report_spec = importlib.util.spec_from_file_location("capacity_report", path)
    assert report_spec and report_spec.loader
    report = importlib.util.module_from_spec(report_spec)
    report_spec.loader.exec_module(report)
    assert report.distribution([None])["median"] is None
    assert report.distribution([1, 2, 3])["p95"] is None
    assert report.distribution(list(range(100)))["p95"] == 94.05


def test_worker_capacity_report_allows_budget_counts_but_not_tokenizer_metadata():
    assignment = next(
        node
        for node in ast.parse(observer.JOB_CODE).body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "allowed" for target in node.targets)
    )
    allowed = set(ast.literal_eval(assignment.value))
    assert {
        "prompt_tokens",
        "output_reserved",
        "context_limit",
        "over_by",
        "preflight_gateway_mismatch",
        "exact_count_failed",
    } <= allowed
    assert allowed.isdisjoint({"method", "tokenizer_sha256"})
