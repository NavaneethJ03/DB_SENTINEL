import asyncio
from db_sentinel.analyzer import analyze_explain_plan
from db_sentinel.postgres_adapter import DEFAULT_SANDBOX_DSN, PostgresHypoPGAdapter


SLOW_QUERY = "SELECT * FROM orders WHERE customer_id = 42;"
CANDIDATE_DDL = "CREATE INDEX idx_orders_customer_id ON orders(customer_id);"


async def main() -> None:
    print("Connecting to DB-Sentinel PostgreSQL + HypoPG sandbox...")
    adapter = await PostgresHypoPGAdapter.create(dsn=DEFAULT_SANDBOX_DSN)
    try:
        print(f"\n[1/3] Running baseline EXPLAIN (ANALYZE, BUFFERS) for:\n      {SLOW_QUERY}")
        raw_baseline = await adapter.run_explain(SLOW_QUERY)
        baseline = analyze_explain_plan(raw_baseline)
        print(f"      Execution Time : {baseline.execution_time_ms} ms")
        print(f"      Cache Hit Ratio: {baseline.cache_hit_ratio}")
        print(f"      Seq Scans      : {[s.table_name for s in baseline.seq_scans]}")
        print(f"      Needs Attention: {baseline.needs_attention}")

        print(f"\n[2/3] Simulating virtual index via HypoPG (zero disk overhead):\n      {CANDIDATE_DDL}")
        raw_candidate = await adapter.test_index_in_sandbox(CANDIDATE_DDL, SLOW_QUERY)
        plan_node = raw_candidate[0]["Plan"]
        print(f"      Planner Choice : {plan_node.get('Node Type')}")
        print(f"      Total Cost     : {plan_node.get('Total Cost')}")

        print("\n[3/3] Reset complete — zero bytes written to disk, zero table locks held.")
    finally:
        await adapter.close()


if __name__ == "__main__":
    asyncio.run(main())