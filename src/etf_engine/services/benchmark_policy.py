"""Shared benchmark validity and correction policy."""

import json

from etf_engine.settings import settings


BENCHMARK_METRICS = frozenset({
    "alpha",
    "beta",
    "tracking_error",
})


def has_benchmark(symbol):
    return bool(str(symbol or "").strip())


def strip_unavailable_benchmark_metrics(metrics, symbol):
    if has_benchmark(symbol):
        return metrics

    return {
        code: metric
        for code, metric in metrics.items()
        if code not in BENCHMARK_METRICS
    }


def load_benchmark_corrections():
    path = settings.seed_dir / "benchmark_corrections.json"

    if not path.exists():
        return {}

    return json.loads(path.read_text(encoding="utf-8"))


def approved_benchmark_metric_removal(
    etf_id,
    metric_code,
    previous,
    current,
    corrections,
):
    if metric_code not in BENCHMARK_METRICS:
        return False

    correction = corrections.get(etf_id)

    if not correction:
        return False

    return (
        not has_benchmark(current.get("benchmark_symbol"))
        and previous.get("benchmark_symbol")
        == correction["previous_symbol"]
        and current.get("benchmark_symbol")
        == correction["current_symbol"]
        and correction["previous_symbol"]
        != correction["current_symbol"]
        and bool(correction.get("reason"))
    )
