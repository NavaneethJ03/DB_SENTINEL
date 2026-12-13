import asyncio
from dataclasses import dataclass
from typing import Any, Callable, Awaitable, Optional
from db_sentinel.analyzer import PlanParseError, analyze_explain_plan
from db_sentinel.models import PlanAnalysisReport

# Type alias for an async function that takes a SQL query string and returns raw EXPLAIN JSON
ExplainExecutor = Callable[[str], Awaitable[list[dict[str, Any]]]]


@dataclass(frozen=True)
class QueryBenchmarkResult:
    """Encapsulates the outcome of benchmarking a single SQL query."""
    query: str
    report: Optional[PlanAnalysisReport] = None
    error: Optional[str] = None

    @property
    def succeeded(self) -> bool:
        return self.report is not None and self.error is None


async def benchmark_queries(
    queries: list[str],
    executor: ExplainExecutor,
    max_concurrency: int = 3,
) -> list[QueryBenchmarkResult]:
    """
    Executes EXPLAIN plan collection and analysis across a batch of SQL queries,
    bounding active concurrent database calls via an asyncio.Semaphore.
    """
    if max_concurrency < 1:
        raise ValueError("max_concurrency must be at least 1.")

    semaphore = asyncio.Semaphore(max_concurrency)

    async def _run_single(sql: str) -> QueryBenchmarkResult:
        # Only `max_concurrency` tasks can enter this block simultaneously;
        # extra tasks suspend non-blockingly on the event loop until a permit is released.
        async with semaphore:
            try:
                raw_explain = await executor(sql)
                report = analyze_explain_plan(raw_explain)
                return QueryBenchmarkResult(query=sql, report=report)
            except PlanParseError as exc:
                return QueryBenchmarkResult(query=sql, error=f"Plan parse error: {exc}")
            except Exception as exc:
                return QueryBenchmarkResult(query=sql, error=f"Execution error: {exc}")

    # asyncio.gather preserves the exact order of `queries` even if faster queries finish first
    return await asyncio.gather(*(_run_single(q) for q in queries))