
import pytest
from db_sentinel.agent import (
    AgentStepLog,
    DBSentinelAgent,
    DatabaseToolbox,
    ModelTurn,
)


def _slow_seq_scan_plan() -> list[dict]:
    return [
        {
            "Planning Time": 0.5,
            "Execution Time": 220.0,
            "Plan": {
                "Node Type": "Seq Scan",
                "Relation Name": "orders",
                "Filter": "(customer_id = 42)",
                "Plan Rows": 100,
                "Actual Rows": 50000,
                "Shared Hit Blocks": 50,
                "Shared Read Blocks": 950,
            },
        }
    ]


def _fast_index_scan_plan() -> list[dict]:
    return [
        {
            "Planning Time": 0.3,
            "Execution Time": 4.0,
            "Plan": {
                "Node Type": "Index Scan",
                "Relation Name": "orders",
                "Index Name": "idx_orders_customer_id",
                "Plan Rows": 100,
                "Actual Rows": 100,
                "Shared Hit Blocks": 12,
                "Shared Read Blocks": 0,
            },
        }
    ]


class ScriptedLLM:
    """Deterministic LLM stub that replays a predefined sequence of ModelTurn actions."""

    def __init__(self, turns: list[ModelTurn]) -> None:
        self._turns = list(turns)
        self.calls = 0

    async def next_turn(self, sql_query: str, history: list[AgentStepLog]) -> ModelTurn:
        turn = self._turns[self.calls]
        self.calls += 1
        return turn


def _make_toolbox(baseline_plan: list[dict], sandbox_plan: list[dict]) -> DatabaseToolbox:
    async def fetch_schema(table_name: str) -> str:
        return f"CREATE TABLE {table_name} (id SERIAL PRIMARY KEY, customer_id INT NOT NULL);"

    async def run_explain(sql: str) -> list[dict]:
        return baseline_plan

    async def test_index_in_sandbox(ddl: str, sql: str) -> list[dict]:
        return sandbox_plan

    return DatabaseToolbox(
        fetch_schema=fetch_schema,
        run_explain=run_explain,
        test_index_in_sandbox=test_index_in_sandbox,
    )


@pytest.mark.asyncio
async def test_short_circuits_healthy_query_without_calling_llm():
    llm = ScriptedLLM(turns=[])
    toolbox = _make_toolbox(
        baseline_plan=_fast_index_scan_plan(),
        sandbox_plan=_fast_index_scan_plan(),
    )
    agent = DBSentinelAgent(llm=llm, toolbox=toolbox, max_steps=5)

    result = await agent.optimize_query("SELECT * FROM orders WHERE customer_id = 42;")

    assert result.succeeded is True
    assert result.recommended_ddl is None
    assert llm.calls == 0
    assert len(result.trace) == 1
    assert result.trace[0].tool_name == "baseline_explain"


@pytest.mark.asyncio
async def test_inspects_schema_and_verifies_candidate_index():
    llm = ScriptedLLM(
        turns=[
            ModelTurn(
                thought="Check columns on orders first.",
                tool_name="get_table_schema",
                tool_args={"table_name": "orders"},
            ),
            ModelTurn(
                thought="Test single-column B-tree index on customer_id.",
                tool_name="verify_index",
                tool_args={"ddl": "CREATE INDEX idx_orders_customer_id ON orders(customer_id);"},
            ),
        ]
    )
    toolbox = _make_toolbox(
        baseline_plan=_slow_seq_scan_plan(),
        sandbox_plan=_fast_index_scan_plan(),
    )
    agent = DBSentinelAgent(llm=llm, toolbox=toolbox, max_steps=5)

    result = await agent.optimize_query("SELECT * FROM orders WHERE customer_id = 42;")

    assert result.succeeded is True
    assert result.recommended_ddl == "CREATE INDEX idx_orders_customer_id ON orders(customer_id);"
    assert result.verdict is not None
    assert result.verdict.approved is True
    assert result.verdict.speedup_pct > 95.0
    assert [step.tool_name for step in result.trace] == [
        "baseline_explain",
        "get_table_schema",
        "verify_index",
    ]


@pytest.mark.asyncio
async def test_blocks_malicious_ddl_and_trips_circuit_breaker():
    llm = ScriptedLLM(
        turns=[
            ModelTurn(
                thought="Attempt destructive SQL.",
                tool_name="verify_index",
                tool_args={"ddl": "DROP TABLE orders;"},
            ),
            ModelTurn(
                thought="Propose ineffective index that fails speedup gate.",
                tool_name="verify_index",
                tool_args={"ddl": "CREATE INDEX idx_orders_id ON orders(id);"},
            ),
        ]
    )
    # Sandbox still returns slow plan so speedup is 0% (rejected)
    toolbox = _make_toolbox(
        baseline_plan=_slow_seq_scan_plan(),
        sandbox_plan=_slow_seq_scan_plan(),
    )
    agent = DBSentinelAgent(llm=llm, toolbox=toolbox, max_steps=2)

    result = await agent.optimize_query("SELECT * FROM orders WHERE customer_id = 42;")

    assert result.succeeded is False
    assert result.recommended_ddl is None
    assert result.trace[1].action_type == "rejected_tool"
    assert "GUARDRAIL BLOCKED DDL" in result.trace[1].observation
    assert "Circuit breaker triggered" in result.summary