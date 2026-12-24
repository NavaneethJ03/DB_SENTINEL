import asyncio
from dataclasses import asdict
import json

from db_sentinel.postgres_adapter import DEFAULT_SANDBOX_DSN, PostgresHypoPGAdapter
from db_sentinel.workload import recommend_composite_indexes

SAMPLE_WORKLOAD: list[tuple[str, int]] = [
    ("SELECT * FROM orders WHERE customer_id = 42;", 10),
    ("SELECT * FROM orders WHERE customer_id = 42 ORDER BY created_at DESC;", 5),
    ("SELECT * FROM orders WHERE status = 'PAID';", 8),
    ("SELECT * FROM orders WHERE customer_id = 100 AND created_at >= '2025-01-01';", 4),
    ("SELECT * FROM orders WHERE status = 'PENDING' ORDER BY created_at DESC;", 6),
]


async def main() -> None:
    print("=== 1. AST Predicate Extraction & Prefix Deduplication ===")
    recommendations = recommend_composite_indexes(SAMPLE_WORKLOAD, write_penalty_per_col=0.25)
    candidate_ddls = [rec.ddl for rec in recommendations]

    for rec in recommendations:
        print(
            f"  [score={rec.score:5.2f} | covers={rec.covered_queries:2d} execs] {rec.ddl}"
        )

    print("\n=== 2. Joint HypoPG Workload Evaluation ===")
    adapter = await PostgresHypoPGAdapter.create(dsn=DEFAULT_SANDBOX_DSN)
    try:
        result = await adapter.evaluate_workload(
            queries=SAMPLE_WORKLOAD,
            candidate_ddls=candidate_ddls,
        )
        print(json.dumps(asdict(result), indent=2))
    finally:
        await adapter.close()


if __name__ == "__main__":
    asyncio.run(main())