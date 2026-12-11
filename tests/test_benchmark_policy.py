from etf_engine.services.benchmark_policy import (
    BENCHMARK_METRICS,
    has_benchmark,
    strip_unavailable_benchmark_metrics,
    approved_benchmark_metric_removal,
)


def test_blank_benchmark_removes_relative_metrics():
    metrics = {
        code: {"value": 1}
        for code in BENCHMARK_METRICS
    }
    metrics["total_return_1y"] = {"value": 10}

    for symbol in ("", None, "  "):
        assert not has_benchmark(symbol)
        assert strip_unavailable_benchmark_metrics(
            metrics, symbol
        ) == {"total_return_1y": {"value": 10}}


def test_configured_benchmark_preserves_metrics():
    metrics = {
        "alpha": {"value": 1},
        "beta": {"value": 2},
    }

    assert strip_unavailable_benchmark_metrics(
        metrics, "VALID"
    ) == metrics


def test_generic_approved_correction():
    corrections = {
        "TEST-ETF": {
            "previous_symbol": "WRONG",
            "current_symbol": "",
            "reason": "Verified incorrect benchmark",
        }
    }

    previous = {"benchmark_symbol": "WRONG"}
    current = {"benchmark_symbol": ""}

    for code in BENCHMARK_METRICS:
        assert approved_benchmark_metric_removal(
            "TEST-ETF",
            code,
            previous,
            current,
            corrections,
        )

    assert not approved_benchmark_metric_removal(
        "TEST-ETF",
        "total_return_1y",
        previous,
        current,
        corrections,
    )


def test_unapproved_removal_rejected():
    previous = {"benchmark_symbol": "VALID"}
    current = {"benchmark_symbol": ""}

    assert not approved_benchmark_metric_removal(
        "TEST-ETF",
        "beta",
        previous,
        current,
        {},
    )


def test_mismatched_correction_rejected():
    corrections = {
        "TEST-ETF": {
            "previous_symbol": "WRONG",
            "current_symbol": "",
            "reason": "Verified correction",
        }
    }

    assert not approved_benchmark_metric_removal(
        "TEST-ETF",
        "beta",
        {"benchmark_symbol": "OTHER"},
        {"benchmark_symbol": ""},
        corrections,
    )
