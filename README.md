# DB-Sentinel

**Deterministic AI & Systems SQL Index/Query Reviewer** powered by PostgreSQL 16, `HypoPG` virtual indexes, `asyncio`, and **FastMCP**.

`DB-Sentinel` diagnoses real `EXPLAIN (ANALYZE, BUFFERS)` execution trees, simulates candidate B-tree indexes **purely in memory** (zero disk overhead, zero table locks), and enforces strict DDL allowlist guardrails before approving any recommendation.

## Architecture

```mermaid
flowchart LR
    Q[Slow SQL Query] --> B[Step 0: Deterministic EXPLAIN]
    B -->|Healthy| OK[Short-Circuit: 0 LLM Tokens]
    B -->|Bottleneck| A[Bounded Agent Loop]
    A --> S[get_table_schema]
    A --> V[verify_index]
    V --> G[Regex DDL Allowlist + HypoPG Sandbox]
    G --> R[Approved / Rejected Verdict + Audit Trace]
```
