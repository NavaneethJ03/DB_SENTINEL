import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Literal, Optional, Protocol
from db_sentinel.analyzer import analyze_explain_plan
from db_sentinel.models import PlanAnalysisReport
from db_sentinel.verifier import (
    UnsafeDDLError,
    VerificationVerdict,
    validate_safe_index_ddl,
    verify_index_candidate,
)


@dataclass(frozen=True)
class AgentStepLog:
    """Immutable observability record for a single step in the agent loop."""
    step_number: int
    action_type: Literal["tool_call", "final_answer", "rejected_tool"]
    tool_name: Optional[str] = None
    tool_args: dict[str, Any] = field(default_factory=dict)
    observation: str = ""
    latency_ms: float = 0.0


@dataclass(frozen=True)
class AgentRunResult:
    """Final structured output returned by DBSentinelAgent."""
    succeeded: bool
    recommended_ddl: Optional[str]
    verdict: Optional[VerificationVerdict]
    summary: str
    trace: list[AgentStepLog] = field(default_factory=list)


@dataclass(frozen=True)
class ModelTurn:
    """Represents one structured decision emitted by an LLM backend."""
    thought: str
    tool_name: Optional[str] = None
    tool_args: dict[str, Any] = field(default_factory=dict)
    final_summary: Optional[str] = None


class LLMClient(Protocol):
    """Protocol for any LLM provider (Ollama, Gemini, OpenAI, or deterministic test mock)."""
    async def next_turn(
        self,
        sql_query: str,
        history: list[AgentStepLog],
    ) -> ModelTurn:
        ...


@dataclass
class DatabaseToolbox:
    """Strict, least-privilege toolset exposed to the AI agent."""
    fetch_schema: Callable[[str], Awaitable[str]]
    run_explain: Callable[[str], Awaitable[list[dict[str, Any]]]]
    test_index_in_sandbox: Callable[[str, str], Awaitable[list[dict[str, Any]]]]

    async def execute_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        baseline_report: Optional[PlanAnalysisReport],
    ) -> tuple[str, Optional[str], Optional[VerificationVerdict]]:
        """
        Dispatches a single tool call safely.
        Returns: (observation_text, approved_ddl_or_none, verdict_or_none)
        """
        if tool_name == "get_table_schema":
            table_name = str(args.get("table_name", "")).strip()
            if not table_name.isidentifier():
                return f"Error: invalid table identifier {table_name!r}.", None, None
            schema_ddl = await self.fetch_schema(table_name)
            return f"Schema for {table_name}:\n{schema_ddl}", None, None

        if tool_name == "verify_index":
            if baseline_report is None:
                return "Error: baseline EXPLAIN report not yet collected.", None, None

            raw_ddl = str(args.get("ddl", ""))
            sql_query = str(args.get("sql_query", ""))
            try:
                safe_ddl = validate_safe_index_ddl(raw_ddl)
            except UnsafeDDLError as exc:
                return f"GUARDRAIL BLOCKED DDL: {exc}", None, None

            post_index_explain = await self.test_index_in_sandbox(safe_ddl, sql_query)
            candidate_report = analyze_explain_plan(post_index_explain)
            verdict = verify_index_candidate(baseline_report, candidate_report)

            if verdict.approved:
                return f"APPROVED: {verdict.reason}", safe_ddl, verdict
            return f"REJECTED: {verdict.reason}", None, verdict

        return f"Error: unknown tool {tool_name!r}.", None, None


class DBSentinelAgent:
    """
    Bounded tool-calling agent that diagnoses slow SQL queries, inspects table schemas,
    and verifies candidate indexes through a deterministic sandbox gate.
    """

    def __init__(self, llm: LLMClient, toolbox: DatabaseToolbox, max_steps: int = 5) -> None:
        if max_steps < 1:
            raise ValueError("max_steps must be at least 1.")
        self.llm = llm
        self.toolbox = toolbox
        self.max_steps = max_steps

    async def optimize_query(self, sql_query: str) -> AgentRunResult:
        trace: list[AgentStepLog] = []
        approved_ddl: Optional[str] = None
        last_verdict: Optional[VerificationVerdict] = None

        # Step 0: Always collect deterministic baseline telemetry before invoking the LLM
        t0 = time.perf_counter()
        raw_baseline = await self.toolbox.run_explain(sql_query)
        baseline_report = analyze_explain_plan(raw_baseline)
        baseline_ms = round((time.perf_counter() - t0) * 1000, 2)

        trace.append(
            AgentStepLog(
                step_number=0,
                action_type="tool_call",
                tool_name="baseline_explain",
                tool_args={"sql_query": sql_query},
                observation=(
                    f"Baseline exec={baseline_report.execution_time_ms}ms, "
                    f"cache_hit={baseline_report.cache_hit_ratio}, "
                    f"seq_scans={[s.table_name for s in baseline_report.seq_scans]}"
                ),
                latency_ms=baseline_ms,
            )
        )

        if not baseline_report.needs_attention:
            return AgentRunResult(
                succeeded=True,
                recommended_ddl=None,
                verdict=None,
                summary="Query plan is already healthy; no index changes required.",
                trace=trace,
            )

        for step in range(1, self.max_steps + 1):
            turn = await self.llm.next_turn(sql_query=sql_query, history=trace)

            if turn.tool_name is None:
                summary = turn.final_summary or turn.thought
                trace.append(
                    AgentStepLog(
                        step_number=step,
                        action_type="final_answer",
                        observation=summary,
                    )
                )
                return AgentRunResult(
                    succeeded=approved_ddl is not None,
                    recommended_ddl=approved_ddl,
                    verdict=last_verdict,
                    summary=summary,
                    trace=trace,
                )

            step_start = time.perf_counter()
            args = dict(turn.tool_args)
            if turn.tool_name == "verify_index" and "sql_query" not in args:
                args["sql_query"] = sql_query

            obs, verified_ddl, verdict = await self.toolbox.execute_tool(
                tool_name=turn.tool_name,
                args=args,
                baseline_report=baseline_report,
            )
            elapsed_ms = round((time.perf_counter() - step_start) * 1000, 2)
            blocked = obs.startswith("GUARDRAIL BLOCKED")

            trace.append(
                AgentStepLog(
                    step_number=step,
                    action_type="rejected_tool" if blocked else "tool_call",
                    tool_name=turn.tool_name,
                    tool_args=args,
                    observation=obs,
                    latency_ms=elapsed_ms,
                )
            )

            if verified_ddl is not None and verdict is not None:
                approved_ddl = verified_ddl
                last_verdict = verdict
                return AgentRunResult(
                    succeeded=True,
                    recommended_ddl=approved_ddl,
                    verdict=last_verdict,
                    summary=verdict.reason,
                    trace=trace,
                )

        return AgentRunResult(
            succeeded=False,
            recommended_ddl=None,
            verdict=last_verdict,
            summary=f"Circuit breaker triggered: reached max_steps={self.max_steps} without a verified index.",
            trace=trace,
        )