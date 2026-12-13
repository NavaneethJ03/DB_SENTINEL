import asyncio
import pytest
from db_sentinel.runner import benchmark_queries


def _make_sample_plan(exec_time: float, rows: int = 10) -> list[dict]:
    return [
        {
            "Planning Time": 0.2,
            "Execution Time": exec_time,
            "Plan": {
                "Node Type": "Index Scan",
                "Relation Name": "accounts",
                "Plan Rows": rows,
                "Actual Rows": rows,
                "Shared Hit Blocks": 5,
                "Shared Read Blocks": 0,
            },
        }
    ]


@pytest.mark.asyncio
async def test_semaphore_enforces_max_concurrency_and_preserves_order():
    active_workers = 0
    peak_workers = 0

    async def fake_executor(sql: str) -> list[dict]:
        nonlocal active_workers, peak_workers
        active_workers += 1
        peak_workers = max(peak_workers, active_workers)
        try:
            # Simulate non-blocking I/O delay so tasks overlap on the event loop
            await asyncio.sleep(0.02)
            query_idx = int(sql.split("_")[1])
            return _make_sample_plan(exec_time=float(query_idx))
        finally:
            active_workers -= 1

    queries = [f"SELECT_{i}" for i in range(10)]
    results = await benchmark_queries(queries, executor=fake_executor, max_concurrency=3)

    assert len(results) == 10
    assert peak_workers == 3
    assert active_workers == 0
    # Verify output order matches input order despite concurrent execution
    assert [r.query for r in results] == queries
    assert [r.report.execution_time_ms for r in results] == [float(i) for i in range(10)]


@pytest.mark.asyncio
async def test_isolates_single_query_failure_without_crashing_batch():
    async def flaky_executor(sql: str) -> list[dict]:
        if "BROKEN" in sql:
            raise RuntimeError("syntax error at or near 'BROKEN'")
        return _make_sample_plan(exec_time=2.5)

    queries = ["SELECT 1;", "SELECT BROKEN;", "SELECT 2;"]
    results = await benchmark_queries(queries, executor=flaky_executor, max_concurrency=2)

    assert results[0].succeeded is True
    assert results[0].report.execution_time_ms == 2.5

    assert results[1].succeeded is False
    assert results[1].report is None
    assert "Execution error" in results[1].error

    assert results[2].succeeded is True
    assert results[2].report.execution_time_ms == 2.5


@pytest.mark.asyncio
async def test_invalid_concurrency_raises_value_error():
    async def noop_executor(sql: str) -> list[dict]:
        return []

    with pytest.raises(ValueError):
        await benchmark_queries(["SELECT 1;"], executor=noop_executor, max_concurrency=0)