import json
from types import SimpleNamespace

import pandas as pd
import pytest

from etf_engine import pipeline
from etf_engine.services.holding_service import (
    HoldingSyncResult,
)
from tests.pipeline.test_pipeline_bootstrap import entity


@pytest.mark.parametrize(
    "price_fallback,benchmark_fallback,benchmark_failure",
    [
        (True, False, False),
        (False, True, False),
        (False, False, True),
        (False, False, False),
    ],
)
def test_pipeline_metric_degradation(
    tmp_path,
    monkeypatch,
    price_fallback,
    benchmark_fallback,
    benchmark_failure,
):
    selected = entity("TW-TEST", "TW")

    class Seed:
        def entities(self):
            return [selected]

    prices = pd.DataFrame(
        {
            "close": [100.0, 101.0],
            "adj_close": [100.0, 101.0],
        },
        index=pd.date_range(
            "2026-07-28", periods=2
        ),
    )

    class Prices:
        def sync(self, target, start, end):
            is_benchmark = (
                target.etf_id != selected.etf_id
            )

            if is_benchmark and benchmark_failure:
                raise RuntimeError(
                    "benchmark unavailable"
                )

            self.used_cached_fallback = (
                benchmark_fallback
                if is_benchmark
                else price_fallback
            )

            self.last_fetch_errors = (
                ["offline provider unavailable"]
                if self.used_cached_fallback
                else []
            )

            return prices.copy()

    holdings_calls = []

    class Holdings:
        def sync_with_status(self, target):
            holdings_calls.append(target.etf_id)

            return HoldingSyncResult(
                rows=[], fetched=False
            )

    config = SimpleNamespace(
        normalized_dir=tmp_path / "normalized",
        state_dir=tmp_path / "state",
        public_dir=tmp_path / "public",
        ensure_dirs=lambda: (
            tmp_path / "state"
        ).mkdir(parents=True, exist_ok=True),
    )

    monkeypatch.setattr(
        pipeline, "settings", config
    )

    monkeypatch.setattr(
        pipeline, "SeedRepository", Seed
    )

    monkeypatch.setattr(
        pipeline, "PriceService", Prices
    )

    monkeypatch.setattr(
        pipeline, "HoldingService", Holdings
    )

    metric_calls = []

    def calculate(etf_id, frame, benchmark):
        metric_calls.append(
            (etf_id, benchmark is not None)
        )

        return [{
            "etf_id": etf_id,
            "metric_code": "total_return_1y",
            "value": 5.0,
            "as_of": "2026-07-29",
        }]

    monkeypatch.setattr(
        pipeline, "calculate_metrics", calculate
    )

    metric_path = (
        config.normalized_dir
        / "metrics"
        / "latest.json"
    )

    previous = [{
        "etf_id": selected.etf_id,
        "metric_code": "total_return_1y",
        "value": 4.0,
        "as_of": "2026-07-28",
    }]

    pipeline._write_json(
        metric_path, previous
    )

    state = pipeline.run(
        "TW",
        bootstrap_limit=0,
        publish=False,
    )

    saved = json.loads(
        metric_path.read_text()
    )

    assert holdings_calls == [
        selected.etf_id
    ]

    assert state["published"] is False

    assert not (
        config.state_dir / ".active_run.json"
    ).exists()

    assert not (
        config.state_dir
        / ".pending_run_checkpoint.json"
    ).exists()

    if price_fallback:
        assert metric_calls == []
        assert saved == previous
        assert state["metrics_refreshed"] == 0

        assert state["metrics_degraded"] == {
            selected.etf_id:
                "price_cached_fallback",
        }

    else:
        expected_benchmark = not (
            benchmark_fallback
            or benchmark_failure
        )

        assert metric_calls == [
            (
                selected.etf_id,
                expected_benchmark,
            )
        ]

        assert saved[0]["value"] == 5.0
        assert state["metrics_refreshed"] == 1

        if expected_benchmark:
            assert state["metrics_degraded"] == {}
        else:
            assert state["metrics_degraded"] == {
                selected.etf_id:
                    "benchmark_unavailable",
            }

        if benchmark_fallback:
            assert state["benchmark_degraded"][
                selected.benchmark_symbol
            ] == "cached_fallback"
