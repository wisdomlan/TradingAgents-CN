"""多源校准与清洗逻辑单元测试"""
from __future__ import annotations

import asyncio

import pytest

from app.services.data_sources.manager import DataSourceManager


class _FakeAdapter:
    def __init__(self, name: str, bars, delay: float = 0):
        self.name = name
        self._bars = bars
        self._priority = 2
        self.delay = delay
        self.calls = 0

    @property
    def priority(self) -> int:
        return getattr(self, "_priority", 2)

    async def get_kline(self, **kwargs):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        return self._bars

    def is_available(self):
        return True


def _manager(left, right, *, delays=(0, 0)):
    manager = DataSourceManager.__new__(DataSourceManager)
    manager.adapters = [
        _FakeAdapter("primary", left, delays[0]),
        _FakeAdapter("backup", right, delays[1]),
    ]
    manager.consistency_checker = None
    return manager


@pytest.mark.asyncio
async def test_consensus_consistent():
    bars = [{"time": "2026-01-05", "close": 10.0, "volume": 1000}]
    manager = _manager(bars, [dict(bars[0])])
    items, source, report = await manager.get_kline_with_consensus("000001")
    assert source == "primary"
    assert report["status"] == "consistent"
    assert report["usable"] is True


@pytest.mark.asyncio
async def test_consensus_detects_price_difference():
    left = [{"time": "2026-01-05", "close": 10.0}]
    right = [{"time": "2026-01-05", "close": 11.0}]
    manager = _manager(left, right)
    _, _, report = await manager.get_kline_with_consensus("000001")
    assert report["status"] == "conflict"
    assert report["difference_count"] == 1
    assert report["differences"][0]["field"] == "close"


@pytest.mark.asyncio
async def test_consensus_cleans_nan_values():
    dirty = [{"time": "2026-01-05", "close": float("nan"), "volume": 1000}]
    manager = _manager(dirty, [])
    items, _, report = await manager.get_kline_with_consensus(
        "000001", cross_check=False
    )
    assert "close" not in items[0]
    assert report["status"] == "single_source"


@pytest.mark.asyncio
async def test_consensus_fails_when_all_sources_empty():
    manager = _manager([], [])
    items, source, report = await manager.get_kline_with_consensus("000001")
    assert items is None
    assert source is None
    assert report["status"] == "failed"


@pytest.mark.asyncio
async def test_consensus_fetches_adapters_concurrently():
    bars = [{"time": "2026-01-05", "close": 10.0}]
    manager = _manager(bars, [dict(bars[0])], delays=(0.2, 0.2))
    loop = asyncio.get_running_loop()
    started = loop.time()
    _, _, report = await manager.get_kline_with_consensus("000001")
    elapsed = loop.time() - started

    assert [adapter.calls for adapter in manager.adapters] == [1, 1]
    assert report["status"] == "consistent"
    # 并行拉取耗时应显著低于串行 0.4s
    assert elapsed < 0.35


@pytest.mark.parametrize("value", [float("inf"), "abc", None])
def test_sanitize_bars_removes_invalid_numbers(value):
    manager = DataSourceManager.__new__(DataSourceManager)
    cleaned = manager._sanitize_bars([{"close": value, "time": "2026-01-05"}])
    assert "close" not in cleaned[0]
