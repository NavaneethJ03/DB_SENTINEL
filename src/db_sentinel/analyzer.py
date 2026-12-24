from typing import Any
from db_sentinel.models import (
    PlanAnalysisReport,
    SeqScanFinding,
    StatsDriftFinding,
)

DEFAULT_MIN_SEQ_SCAN_ROWS = 1_000
DEFAULT_DRIFT_THRESHOLD = 10.0


class PlanParseError(ValueError):
    """Raised when the EXPLAIN payload is empty or structurally invalid."""


def analyze_explain_plan(
    explain_payload: list[dict[str, Any]],
    min_seq_scan_rows: int = DEFAULT_MIN_SEQ_SCAN_ROWS,
    drift_threshold: float = DEFAULT_DRIFT_THRESHOLD,
) -> PlanAnalysisReport:
    """
    Recursively inspects a PostgreSQL EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) tree
    and extracts execution bottlenecks, stale planner statistics, buffer cache ratios,
    and root planner Total Cost.
    """
    if not explain_payload or not isinstance(explain_payload, list):
        raise PlanParseError("EXPLAIN payload must be a non-empty list of plan objects.")

    top_entry = explain_payload[0]
    root_plan = top_entry.get("Plan")
    if not isinstance(root_plan, dict):
        raise PlanParseError("Missing or invalid 'Plan' root node in EXPLAIN payload.")

    execution_time_ms = float(top_entry.get("Execution Time", 0.0))
    planning_time_ms = float(top_entry.get("Planning Time", 0.0))
    total_cost = float(root_plan.get("Total Cost", 0.0))

    seq_scans: list[SeqScanFinding] = []
    stats_drift_nodes: list[StatsDriftFinding] = []
    buffer_totals = {"hits": 0, "reads": 0}

    def _walk_plan_node(node: dict[str, Any]) -> None:
        node_type = str(node.get("Node Type", "Unknown"))
        relation_name = node.get("Relation Name")
        actual_rows = int(node.get("Actual Rows", 0))
        plan_rows = int(node.get("Plan Rows", 0))

        # 1. Accumulate OS/Postgres shared buffer cache hits vs. physical disk reads
        buffer_totals["hits"] += int(node.get("Shared Hit Blocks", 0))
        buffer_totals["reads"] += int(node.get("Shared Read Blocks", 0))

        # 2. Detect large Sequential Scans (high-probability missing index candidates)
        rows_removed = int(node.get("Rows Removed by Filter", 0) or 0)
        rows_scanned = actual_rows + rows_removed
        if node_type == "Seq Scan" and relation_name and rows_scanned >= min_seq_scan_rows:
            seq_scans.append(
                SeqScanFinding(
                    table_name=str(relation_name),
                    actual_rows=rows_scanned,
                    filter_condition=node.get("Filter"),
                )
            )

        # 3. Detect severe cardinality estimation drift (indicates stale ANALYZE stats)
        if actual_rows > 0 or plan_rows > 0:
            larger = max(actual_rows, plan_rows)
            smaller = max(1, min(actual_rows, plan_rows))
            ratio = larger / smaller
            if ratio >= drift_threshold:
                stats_drift_nodes.append(
                    StatsDriftFinding(
                        node_type=node_type,
                        relation_name=str(relation_name) if relation_name else None,
                        estimated_rows=plan_rows,
                        actual_rows=actual_rows,
                        drift_ratio=round(ratio, 2),
                    )
                )

        # 4. Recurse into child execution nodes
        for child_node in node.get("Plans", []):
            if isinstance(child_node, dict):
                _walk_plan_node(child_node)

    _walk_plan_node(root_plan)

    total_blocks = buffer_totals["hits"] + buffer_totals["reads"]
    cache_hit_ratio = (
        round(buffer_totals["hits"] / total_blocks, 4) if total_blocks > 0 else 1.0
    )

    return PlanAnalysisReport(
        execution_time_ms=execution_time_ms,
        planning_time_ms=planning_time_ms,
        shared_hit_blocks=buffer_totals["hits"],
        shared_read_blocks=buffer_totals["reads"],
        cache_hit_ratio=cache_hit_ratio,
        seq_scans=seq_scans,
        stats_drift_nodes=stats_drift_nodes,
        total_cost=total_cost,
    )