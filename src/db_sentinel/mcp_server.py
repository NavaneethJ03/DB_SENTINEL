import os
from dataclasses import asdict
from typing import Any
from fastmcp import FastMCP
from db_sentinel.agent import DBSentinelAgent
from db_sentinel.analyzer import analyze_explain_plan
from db_sentinel.llm_provider import OpenAICompatibleLLMClient
from db_sentinel.postgres_adapter import DEFAULT_SANDBOX_DSN, PostgresHypoPGAdapter

mcp = FastMCP(name="DB-Sentinel")


@mcp.tool
async def analyze_query(sql_query: str) -> dict[str, Any]:
    """Run a deterministic read-only EXPLAIN (ANALYZE, BUFFERS) diagnostic on a SQL query."""
    dsn = os.getenv("DATABASE_URL", DEFAULT_SANDBOX_DSN)
    adapter = await PostgresHypoPGAdapter.create(dsn=dsn)
    try:
        raw_plan = await adapter.run_explain(sql_query)
        report = analyze_explain_plan(raw_plan)
        return asdict(report)
    finally:
        await adapter.close()


@mcp.tool
async def optimize_query(sql_query: str, max_steps: int = 5) -> dict[str, Any]:
    """
    Diagnose a slow SQL query and propose a verified B-tree index using HypoPG
    simulation with zero disk overhead and strict DDL allowlist guardrails.
    """
    dsn = os.getenv("DATABASE_URL", DEFAULT_SANDBOX_DSN)
    adapter = await PostgresHypoPGAdapter.create(dsn=dsn)
    llm = OpenAICompatibleLLMClient()
    try:
        agent = DBSentinelAgent(llm=llm, toolbox=adapter.as_toolbox(), max_steps=max_steps)
        result = await agent.optimize_query(sql_query)
        return asdict(result)
    finally:
        await adapter.close()


if __name__ == "__main__":
    mcp.run()