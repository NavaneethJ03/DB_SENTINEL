import json
import os
import re
from typing import Any, Optional
import httpx
from db_sentinel.agent import AgentStepLog, ModelTurn

SYSTEM_PROMPT = """You are DB-Sentinel, a senior PostgreSQL performance engineer.
Your job is to diagnose slow SQL queries and propose a minimal, high-impact B-tree index.

Available tools:
1. get_table_schema(table_name: str) -> Returns CREATE TABLE columns and existing indexes.
2. verify_index(ddl: str, sql_query: str) -> Safely simulates a single CREATE INDEX statement via HypoPG and checks if it improves the plan.

Rules:
- Respond ONLY with a single valid JSON object. No markdown prose outside the JSON.
- Always inspect the table schema before proposing an index if you haven't seen it yet.
- Only propose valid single CREATE INDEX statements in verify_index. Never propose DROP/DELETE/ALTER.
- If no index is needed or you are done, set "tool_name": null and provide "final_summary".

JSON schema:
{
  "thought": "brief reasoning for this step",
  "tool_name": "get_table_schema" | "verify_index" | null,
  "tool_args": { ... },
  "final_summary": "optional final summary when tool_name is null"
}"""

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    """Extracts a JSON object from raw model output, tolerating markdown code fences."""
    cleaned = raw_text.strip()
    fence_match = _JSON_FENCE_RE.search(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ValueError(f"LLM did not return valid JSON: {exc}\nRaw output: {raw_text!r}") from exc

    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object from LLM, got {type(parsed).__name__}.")
    return parsed


class OpenAICompatibleLLMClient:
    """
    Universal LLMClient implementation supporting any OpenAI-compatible
    /v1/chat/completions endpoint (Ollama, OpenRouter, Gemini compat, OpenAI).
    """

    def __init__(
        self,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout_seconds: float = 60.0,
    ) -> None:
        self.base_url = (base_url or os.getenv("LLM_BASE_URL", "http://localhost:11434/v1")).rstrip("/")
        self.model = model or os.getenv("LLM_MODEL", "qwen3.5:9b")
        self.api_key = api_key or os.getenv("LLM_API_KEY", "ollama")
        self.timeout_seconds = timeout_seconds

    def _build_messages(self, sql_query: str, history: list[AgentStepLog]) -> list[dict[str, str]]:
        history_lines = [
            f"Step {h.step_number} [{h.action_type}] tool={h.tool_name} "
            f"args={json.dumps(h.tool_args)} -> {h.observation}"
            for h in history
        ]
        user_content = (
            f"Target SQL query:\n```sql\n{sql_query}\n```\n\n"
            f"Execution history so far:\n" + ("\n".join(history_lines) if history_lines else "(none)")
            + "\n\nChoose the next action as a JSON object."
        )
        return [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ]

    async def next_turn(self, sql_query: str, history: list[AgentStepLog]) -> ModelTurn:
        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": self._build_messages(sql_query, history),
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
        }

        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            response = await client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            data = response.json()

        content = data["choices"][0]["message"]["content"]
        parsed = _extract_json_object(content)

        tool_name = parsed.get("tool_name")
        if tool_name is not None:
            tool_name = str(tool_name)

        return ModelTurn(
            thought=str(parsed.get("thought", "")),
            tool_name=tool_name,
            tool_args=parsed.get("tool_args") if isinstance(parsed.get("tool_args"), dict) else {},
            final_summary=parsed.get("final_summary"),
        )