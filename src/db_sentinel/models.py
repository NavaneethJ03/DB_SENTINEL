from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class SeqScanFinding:
    """Represents a full table scan detected during query execution."""
    table_name: str
    actual_rows: int
    filter_condition: Optional[str] = None


@dataclass(frozen=True)
class StatsDriftFinding:
    """Flags nodes where planner estimates diverge sharply from actual rows (stale ANALYZE stats)."""
    node_type: str
    relation_name: Optional[str]
    estimated_rows: int
    actual_rows: int
    drift_ratio: float


@dataclass(frozen=True)
class PlanAnalysisReport:
    """Structured diagnostic report extracted from PostgreSQL EXPLAIN (ANALYZE, BUFFERS)."""
    execution_time_ms: float
    planning_time_ms: float
    shared_hit_blocks: int
    shared_read_blocks: int
    cache_hit_ratio: float
    seq_scans: list[SeqScanFinding] = field(default_factory=list)
    stats_drift_nodes: list[StatsDriftFinding] = field(default_factory=list)
    total_cost: float = 0.0

    @property
    def needs_attention(self) -> bool:
        """Returns True if the query exhibits sequential scan bottlenecks or stale statistics."""
        return bool(self.seq_scans or self.stats_drift_nodes or self.cache_hit_ratio < 0.90)

@dataclass(frozen=True)
class WorkloadEvaluationResult:
    """Result of jointly evaluating multiple candidate virtual indexes in HypoPG."""
    candidate_ddls: list[str]
    total_queries: int
    total_weight: int
    baseline_weighted_cost: float
    after_weighted_cost: float
    cost_reduction_pct: float
    per_query: list[dict[str, float | int | str]]