from dataclasses import dataclass
import sqlglot
from sqlglot import exp
from db_sentinel.models import PlanAnalysisReport


class UnsafeDDLError(ValueError):
    """Raised when a proposed SQL statement violates sandbox DDL allowlist rules."""


@dataclass(frozen=True)
class VerificationVerdict:
    """Deterministic pass/fail decision for a candidate index optimization."""
    approved: bool
    speedup_pct: float
    seq_scans_before: int
    seq_scans_after: int
    reason: str
    metric_source: str = "exec_time"  # "planner_cost" or "exec_time"


def validate_safe_index_ddl(ddl: str) -> str:
    """
    Validates via PostgreSQL AST parsing (sqlglot) that a proposed DDL statement
    is strictly a single CREATE [UNIQUE] INDEX command with no chained statements
    or destructive keywords.
    """
    if not ddl or not isinstance(ddl, str):
        raise UnsafeDDLError("DDL statement must be a non-empty string.")

    cleaned = ddl.strip()
    try:
        statements = sqlglot.parse(cleaned, read="postgres")
    except sqlglot.errors.ParseError as exc:
        raise UnsafeDDLError(f"SQL parse error in DDL: {exc}") from exc

    if len(statements) != 1 or statements[0] is None:
        raise UnsafeDDLError(
            f"Expected exactly 1 SQL statement, got {len(statements)}."
        )

    stmt = statements[0]
    if not isinstance(stmt, exp.Create):
        raise UnsafeDDLError(
            f"Rejected disallowed statement type: {type(stmt).__name__}."
        )

    kind = (stmt.args.get("kind") or "").upper()
    if kind not in {"INDEX", "UNIQUE INDEX"}:
        raise UnsafeDDLError(
            f"Rejected CREATE {kind or 'UNKNOWN'}; only INDEX is allowed."
        )

    if any(stmt.find_all((exp.Drop, exp.Delete, exp.Update, exp.Insert, exp.Alter))):
        raise UnsafeDDLError("Rejected nested destructive statement inside DDL AST.")

    return cleaned


def verify_index_candidate(
    baseline: PlanAnalysisReport,
    candidate: PlanAnalysisReport,
    min_speedup_pct: float = 20.0,
) -> VerificationVerdict:
    """
    Compares baseline vs. post-index EXPLAIN reports to deterministically approve
    or reject an AI-proposed index. Uses planner Total Cost reduction when running
    under HypoPG (where candidate.execution_time_ms == 0.0).
    """
    seq_before = len(baseline.seq_scans)
    seq_after = len(candidate.seq_scans)

    # HypoPG planner-only mode: compare Total Cost instead of fake 0.0ms exec time
    if candidate.execution_time_ms == 0.0 and baseline.total_cost > 0.0:
        metric_source = "planner_cost"
        reduction_pct = round(
            ((baseline.total_cost - candidate.total_cost) / baseline.total_cost) * 100.0,
            2,
        )
        detail = (
            f"Verified {reduction_pct}% planner cost reduction "
            f"({baseline.total_cost:.2f} -> {candidate.total_cost:.2f}; "
            f"Seq Scans: {seq_before} -> {seq_after})."
        )
    else:
        metric_source = "exec_time"
        if baseline.execution_time_ms <= 0:
            reduction_pct = 0.0
        else:
            reduction_pct = round(
                (
                    (baseline.execution_time_ms - candidate.execution_time_ms)
                    / baseline.execution_time_ms
                )
                * 100.0,
                2,
            )
        detail = (
            f"Verified {reduction_pct}% latency reduction "
            f"(Seq Scans: {seq_before} -> {seq_after})."
        )

    if seq_after > seq_before:
        return VerificationVerdict(
            approved=False,
            speedup_pct=reduction_pct,
            seq_scans_before=seq_before,
            seq_scans_after=seq_after,
            metric_source=metric_source,
            reason="Candidate plan introduced additional sequential scans.",
        )

    if reduction_pct < min_speedup_pct:
        return VerificationVerdict(
            approved=False,
            speedup_pct=reduction_pct,
            seq_scans_before=seq_before,
            seq_scans_after=seq_after,
            metric_source=metric_source,
            reason=(
                f"Improvement ({reduction_pct}% via {metric_source}) "
                f"is below the {min_speedup_pct}% threshold."
            ),
        )

    return VerificationVerdict(
        approved=True,
        speedup_pct=reduction_pct,
        seq_scans_before=seq_before,
        seq_scans_after=seq_after,
        metric_source=metric_source,
        reason=detail,
    )