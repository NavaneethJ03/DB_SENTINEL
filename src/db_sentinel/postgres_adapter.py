import json
from typing import Any
import asyncpg
from db_sentinel.agent import DatabaseToolbox
from db_sentinel.models import WorkloadEvaluationResult
from db_sentinel.verifier import validate_safe_index_ddl


DEFAULT_SANDBOX_DSN = "postgresql://ai_reader:readonly_pass@localhost:5433/ecommerce_bench"


class PostgresHypoPGAdapter:
    """
    Async PostgreSQL adapter using a least-privilege read-only role and HypoPG
    to inspect schemas, collect EXPLAIN plans, and simulate candidate indexes
    in memory without modifying disk or locking tables.
    """

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    @classmethod
    async def create(
        cls,
        dsn: str = DEFAULT_SANDBOX_DSN,
        min_size: int = 1,
        max_size: int = 5,
    ) -> "PostgresHypoPGAdapter":
        pool = await asyncpg.create_pool(dsn=dsn, min_size=min_size, max_size=max_size)
        return cls(pool)

    async def close(self) -> None:
        await self._pool.close()

    async def fetch_schema(self, table_name: str) -> str:
        """Returns column definitions and existing indexes for a table in the public schema."""
        col_query = """
            SELECT column_name, data_type, is_nullable
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = $1
            ORDER BY ordinal_position;
        """
        idx_query = """
            SELECT indexname, indexdef
            FROM pg_indexes
            WHERE schemaname = 'public' AND tablename = $1;
        """
        async with self._pool.acquire() as conn:
            columns = await conn.fetch(col_query, table_name)
            indexes = await conn.fetch(idx_query, table_name)

        if not columns:
            return f"-- No table named {table_name!r} found in public schema."

        col_lines = [
            f"  {c['column_name']} {c['data_type']}"
            f"{' NOT NULL' if c['is_nullable'] == 'NO' else ''}"
            for c in columns
        ]
        idx_lines = [f"-- Existing index: {i['indexdef']}" for i in indexes]
        schema_str = f"CREATE TABLE {table_name} (\n" + ",\n".join(col_lines) + "\n);"
        if idx_lines:
            schema_str += "\n" + "\n".join(idx_lines)
        return schema_str

    async def run_explain(self, sql_query: str) -> list[dict[str, Any]]:
        """Executes EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) and returns the parsed plan list."""
        cleaned = sql_query.strip().rstrip(";")
        explain_sql = f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {cleaned};"
        async with self._pool.acquire() as conn:
            raw_json = await conn.fetchval(explain_sql)
        return json.loads(raw_json) if isinstance(raw_json, str) else raw_json

    async def test_index_in_sandbox(self, ddl: str, sql_query: str) -> list[dict[str, Any]]:
        """
        Simulates a candidate CREATE INDEX using HypoPG on a single isolated connection,
        runs EXPLAIN to see the planner's choice, and always resets hypothetical indexes.
        """
        cleaned_ddl = ddl.strip().rstrip(";")
        cleaned_sql = sql_query.strip().rstrip(";")
        explain_sql = f"EXPLAIN (FORMAT JSON, COSTS) {cleaned_sql};"

        async with self._pool.acquire() as conn:
            await conn.execute("SELECT hypopg_reset();")
            try:
                await conn.fetch("SELECT * FROM hypopg_create_index($1);", cleaned_ddl)
                raw_json = await conn.fetchval(explain_sql)
            finally:
                await conn.execute("SELECT hypopg_reset();")

        return json.loads(raw_json) if isinstance(raw_json, str) else raw_json

    async def evaluate_workload(
        self,
        queries: list[tuple[str, int]],
        candidate_ddls: list[str],
    ) -> WorkloadEvaluationResult:
        """
        Jointly evaluates a set of candidate CREATE INDEX DDLs against a weighted
        multi-query workload using HypoPG in-memory virtual indexes.
        """
        if not queries:
            return WorkloadEvaluationResult(
                candidate_ddls=candidate_ddls,
                total_queries=0,
                total_weight=0,
                baseline_weighted_cost=0.0,
                after_weighted_cost=0.0,
                cost_reduction_pct=0.0,
                per_query=[],
            )

        safe_ddls = [validate_safe_index_ddl(ddl).rstrip(";") for ddl in candidate_ddls]

        async with self._pool.acquire() as conn:
            await conn.execute("SELECT hypopg_reset();")
            try:
                baseline_costs: list[float] = []
                for sql_query, _ in queries:
                    cleaned_sql = sql_query.strip().rstrip(";")
                    raw_json = await conn.fetchval(f"EXPLAIN (FORMAT JSON, COSTS) {cleaned_sql};")
                    plan = json.loads(raw_json) if isinstance(raw_json, str) else raw_json
                    baseline_costs.append(float(plan[0]["Plan"].get("Total Cost", 0.0)))

                for ddl in safe_ddls:
                    await conn.fetch("SELECT * FROM hypopg_create_index($1);", ddl)

                per_query: list[dict[str, float | int | str]] = []
                baseline_weighted = 0.0
                after_weighted = 0.0
                total_weight = 0

                for (sql_query, freq), before_cost in zip(queries, baseline_costs):
                    cleaned_sql = sql_query.strip().rstrip(";")
                    raw_json = await conn.fetchval(f"EXPLAIN (FORMAT JSON, COSTS) {cleaned_sql};")
                    plan = json.loads(raw_json) if isinstance(raw_json, str) else raw_json
                    after_cost = float(plan[0]["Plan"].get("Total Cost", 0.0))

                    baseline_weighted += before_cost * freq
                    after_weighted += after_cost * freq
                    total_weight += freq

                    delta_pct = (
                        round(((before_cost - after_cost) / before_cost) * 100.0, 2)
                        if before_cost > 0.0
                        else 0.0
                    )
                    per_query.append(
                        {
                            "sql": sql_query,
                            "frequency": freq,
                            "before_cost": round(before_cost, 2),
                            "after_cost": round(after_cost, 2),
                            "reduction_pct": delta_pct,
                        }
                    )

                total_reduction_pct = (
                    round(((baseline_weighted - after_weighted) / baseline_weighted) * 100.0, 2)
                    if baseline_weighted > 0.0
                    else 0.0
                )

                return WorkloadEvaluationResult(
                    candidate_ddls=safe_ddls,
                    total_queries=len(queries),
                    total_weight=total_weight,
                    baseline_weighted_cost=round(baseline_weighted, 2),
                    after_weighted_cost=round(after_weighted, 2),
                    cost_reduction_pct=total_reduction_pct,
                    per_query=per_query,
                )
            finally:
                await conn.execute("SELECT hypopg_reset();")

    def as_toolbox(self) -> DatabaseToolbox:
        """Wraps this adapter into the protocol-typed DatabaseToolbox expected by DBSentinelAgent."""
        return DatabaseToolbox(
            fetch_schema=self.fetch_schema,
            run_explain=self.run_explain,
            test_index_in_sandbox=self.test_index_in_sandbox,
        )