import asyncio
from dataclasses import asdict
import json
from db_sentinel.agent import DBSentinelAgent
from db_sentinel.llm_provider import OpenAICompatibleLLMClient
from db_sentinel.postgres_adapter import DEFAULT_SANDBOX_DSN, PostgresHypoPGAdapter

SLOW_QUERY = "SELECT * FROM orders WHERE customer_id = 42;"


async def main() -> None:
    adapter = await PostgresHypoPGAdapter.create(dsn=DEFAULT_SANDBOX_DSN)
    llm = OpenAICompatibleLLMClient(timeout_seconds=180.0)
    try:
        agent = DBSentinelAgent(llm=llm, toolbox=adapter.as_toolbox(), max_steps=5)
        result = await agent.optimize_query(SLOW_QUERY)

        print("\n=== DB-Sentinel Agent Result ===")
        print(json.dumps(asdict(result), indent=2, default=str))
    finally:
        await adapter.close()


if __name__ == "__main__":
    asyncio.run(main())