import json
from typing import Any
import asyncpg
from db_sentinel.agent import DatabaseToolbox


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

    def as_toolbox(self) -> DatabaseToolbox:
        """Wraps this adapter into the protocol-typed DatabaseToolbox expected by DBSentinelAgent."""
        return DatabaseToolbox(
            fetch_schema=self.fetch_schema,
            run_explain=self.run_explain,
            test_index_in_sandbox=self.test_index_in_sandbox,
        )