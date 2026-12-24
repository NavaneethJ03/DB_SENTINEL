# DB-Sentinel

**A deterministic AI & Systems SQL Index/Query Reviewer powered by PostgreSQL 16, HypoPG, sqlglot, AsyncIO, and FastMCP.**

DB-Sentinel pairs a bounded, tool-calling LLM agent with deterministic execution-plan analysis, AST-based DDL validation (`sqlglot`), and in-memory virtual index simulation (`HypoPG`). It diagnoses missing-index bottlenecks, validates candidate DDL via PostgreSQL AST parsing, and proves planner cost improvements **with zero disk bytes written and zero table locks held**.

---

## Key Engineering Highlights

* **Zero-Risk Index Verification (`HypoPG` v1.4.6):** Simulates candidate `CREATE INDEX` statements purely in PostgreSQL's planner memory (`hypopg_create_index` / `hypopg_reset`) instead of mutating live tables.
* **Planner `Total Cost` Verification Gate (`verifier.py`):** Compares apples-to-apples PostgreSQL planner `Total Cost` when evaluating `HypoPG` virtual indexes (reporting `metric_source: "planner_cost"` instead of artificially mixing `EXPLAIN ANALYZE` execution time with planner-only `EXPLAIN`).
* **Deterministic Plan Diagnostics (`analyzer.py`):** Recursive DFS tree walker over `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` payloads that catches:
  * Sequential scans including filtered-out rows (`Actual Rows + Rows Removed by Filter`)
  * Shared buffer cache hit ratios (`Shared Hit Blocks` vs. `Shared Read Blocks`)
  * Planner cardinality estimation drift (stale `ANALYZE` statistics)
  * Root planner `Total Cost`
* **Defense-in-Depth Guardrails (`sqlglot` AST + PostgreSQL RBAC):**
  * Parses candidate DDL into a PostgreSQL AST via `sqlglot` to strictly permit a single `CREATE [UNIQUE] INDEX` statement and reject stacked queries, destructive statements (`DROP`, `DELETE`, `ALTER`, `INSERT`, `UPDATE`), and nested subqueries
  * Least-privilege read-only `ai_reader` role with `statement_timeout = '5s'`
* **Bounded Agent Loop (`agent.py`):** Enforces a max-step circuit breaker, short-circuits healthy queries without calling the LLM, and records every tool call and latency measurement in `AgentStepLog`.
* **Concurrency-Bounded Async Runner (`runner.py`):** Uses `asyncio.Semaphore` for order-preserving, fault-isolated batch benchmarking.
* **Offline-First & MCP-Ready:** Works with any OpenAI-compatible `/v1/chat/completions` endpoint (verified offline with **Ollama `qwen2.5-coder:3b`**) and exposes tools over **FastMCP** (`src/db_sentinel/mcp_server.py`).

---

## Architecture Flow

```text
Slow SQL Query
   │
   ▼
[Step 0: baseline_explain]  ──►  PostgreSQL 16 (ai_reader, 5s timeout)
   │                             EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)
   ▼
Recursive DFS Plan Analyzer ──►  Healthy? Short-circuit (0 LLM calls)
   │
   ▼ (Seq Scan / Drift detected)
Bounded LLM Agent (Ollama / OpenAI-compatible)
   ├── [Step 1: get_table_schema] ──► Inspects columns & existing indexes
   ▼  proposes CREATE INDEX ...
[Step 2: verify_index]
   ├── 1. sqlglot PostgreSQL AST Guard (single CREATE [UNIQUE] INDEX only)
   ├── 2. HypoPG Virtual Index (in-memory, zero locks, zero disk I/O)
   └── 3. Total Cost Reduction Gate (metric_source: "planner_cost")
   │
   ▼
AgentRunResult + AgentStepLog Audit Trace (JSON / FastMCP)

Verified Live Run (Offline Ollama + HypoPG)
Executed against the local Docker sandbox (db_sentinel_sandbox: PostgreSQL 16 + HypoPG v1.4.6, 100,000 rows in orders) using Ollama qwen2.5-coder:3b:

Sandbox Baseline (scripts/demo.py):

Query: SELECT * FROM orders WHERE customer_id = 42;

Baseline: Seq Scans: ['orders'], Needs Attention: True (Cache Hit Ratio: 1.0, Total Cost: 2084.00)

Virtual Index (CREATE INDEX idx_orders_customer_id ON public.orders (customer_id)): Planner switched to Bitmap Heap Scan (Total Cost: 75.16), reset cleanly with zero disk overhead.

End-to-End Agent Output (scripts/run_agent.py):

{
  "succeeded": true,
  "recommended_ddl": "CREATE INDEX idx_orders_customer_id ON public.orders (customer_id)",
  "verdict": {
    "approved": true,
    "speedup_pct": 96.39,
    "seq_scans_before": 1,
    "seq_scans_after": 0,
    "reason": "Verified 96.39% planner cost reduction (2084.00 -> 75.16; Seq Scans: 1 -> 0).",
    "metric_source": "planner_cost"
  },
  "summary": "Verified 96.39% planner cost reduction (2084.00 -> 75.16; Seq Scans: 1 -> 0).",
  "trace": [
    {
      "step_number": 0,
      "action_type": "tool_call",
      "tool_name": "baseline_explain",
      "tool_args": {
        "sql_query": "SELECT * FROM orders WHERE customer_id = 42;"
      },
      "observation": "Baseline exec=26.619ms, cache_hit=1.0, seq_scans=['orders']",
      "latency_ms": 36.95
    },
    {
      "step_number": 1,
      "action_type": "tool_call",
      "tool_name": "get_table_schema",
      "tool_args": {
        "table_name": "orders"
      },
      "observation": "Schema for orders:\nCREATE TABLE orders (\n  id bigint NOT NULL,\n  customer_id integer NOT NULL,\n  status character varying NOT NULL,\n  total_amount numeric NOT NULL,\n  created_at timestamp with time zone NOT NULL\n);\n-- Existing index: CREATE UNIQUE INDEX orders_pkey ON public.orders USING btree (id)",
      "latency_ms": 45.14
    },
    {
      "step_number": 2,
      "action_type": "tool_call",
      "tool_name": "verify_index",
      "tool_args": {
        "ddl": "CREATE INDEX idx_orders_customer_id ON public.orders (customer_id)",
        "sql_query": "SELECT * FROM orders WHERE customer_id = 42;"
      },
      "observation": "APPROVED: Verified 96.39% planner cost reduction (2084.00 -> 75.16; Seq Scans: 1 -> 0).",
      "latency_ms": 20.16
    }
  ]
}

db_sentinel/
├── Dockerfile                  # PostgreSQL 16 + HypoPG v1.4.6 sandbox
├── docker-compose.yml          # Sandbox service on localhost:5433
├── pyproject.toml              # Editable package metadata & pytest config
├── scripts/
│   ├── init.sql                # 100k-row orders seed + ai_reader RBAC role
│   ├── demo.py                 # Direct HypoPG virtual index benchmark
│   └── run_agent.py            # End-to-end DBSentinelAgent runner
├── src/db_sentinel/
│   ├── models.py               # Immutable diagnostic & audit dataclasses (incl. total_cost)
│   ├── analyzer.py             # Recursive EXPLAIN JSON DFS analyzer
│   ├── runner.py               # Semaphore-bounded async batch runner
│   ├── verifier.py             # sqlglot AST DDL guard & Total Cost verification gate
│   ├── agent.py                # Bounded tool-calling agent loop
│   ├── postgres_adapter.py     # asyncpg + HypoPG adapter
│   ├── llm_provider.py         # OpenAI-compatible httpx client
│   └── mcp_server.py           # FastMCP server wrapper
└── tests/                      # 25 passing unit & regression tests

Quickstart (Windows PowerShell)
1. Install Package & Run Unit Tests
PowerShell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -e .
pip install sqlglot
pytest -v
Expected: 25 passed in 0.36s.

2. Start the PostgreSQL 16 + HypoPG Sandbox
PowerShell
docker compose up -d --build
python scripts/demo.py

3. Run the Autonomous Agent Offline with Ollama
PowerShell
ollama pull qwen2.5-coder:3b

$env:LLM_BASE_URL="http://localhost:11434/v1"
$env:LLM_MODEL="qwen2.5-coder:3b"
$env:LLM_API_KEY="ollama"

python scripts/run_agent.py

4. Inspect or Connect the FastMCP Server
PowerShell
fastmcp dev src/db_sentinel/mcp_server.py
To register with Cursor (mcp.json):

{
  "mcpServers": {
    "db-sentinel": {
      "command": "D:\\Desktop\\Projects\\db_sentinel\\venv\\Scripts\\python.exe",
      "args": ["D:\\Desktop\\Projects\\db_sentinel\\src\\db_sentinel\\mcp_server.py"],
      "env": {
        "DATABASE_URL": "postgresql://ai_reader:readonly_pass@localhost:5433/ecommerce_bench",
        "LLM_BASE_URL": "http://localhost:11434/v1",
        "LLM_MODEL": "qwen2.5-coder:3b",
        "LLM_API_KEY": "ollama"
      }
    }
  }
}

Tech Stack
Python 3.13 · PostgreSQL 16 · HypoPG v1.4.6 · sqlglot · AsyncIO · asyncpg · httpx · FastMCP · Ollama (qwen2.5-coder:3b) · Docker · pytest