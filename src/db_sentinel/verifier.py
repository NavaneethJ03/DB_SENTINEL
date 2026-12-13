import re
from dataclasses import dataclass
from db_sentinel.models import PlanAnalysisReport

# Only allow single CREATE [UNIQUE] INDEX statements in the sandbox gate
_ALLOWED_INDEX_DDL = re.compile(
    r"^\s*CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:IF\s+NOT\s+EXISTS\s+)?"
    r"[a-zA-Z_][a-zA-Z0-9_]*\s+ON\s+[a-zA-Z_][a-zA-Z0-9_]*\s*\([^;]+\)\s*;?\s*$",
    re.IGNORECASE,
)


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


def validate_safe_index_ddl(ddl: str) -> str:
    """
    Validates that a proposed DDL statement is strictly a single CREATE INDEX command
    with no chained statements or destructive keywords.
    """
    if not ddl or not isinstance(ddl, str):
        raise UnsafeDDLError("DDL statement must be a non-empty string.")

    cleaned = ddl.strip()
    # Reject multiple statements separated by semicolons
    if ";" in cleaned[:-1]:
        raise UnsafeDDLError("Multiple SQL statements are forbidden in the verification gate.")

    if not _ALLOWED_INDEX_DDL.match(cleaned):
        raise UnsafeDDLError(f"Rejected non-index or malformed DDL: {cleaned!r}")

    return cleaned


def verify_index_candidate(
    baseline: PlanAnalysisReport,
    candidate: PlanAnalysisReport,
    min_speedup_pct: float = 20.0,
) -> VerificationVerdict:
    """
    Compares baseline vs. post-index EXPLAIN reports to deterministically approve
    or reject an AI-proposed index.
    """
    seq_before = len(baseline.seq_scans)
    seq_after = len(candidate.seq_scans)

    if baseline.execution_time_ms <= 0:
        speedup_pct = 0.0
    else:
        speedup_pct = round(
            ((baseline.execution_time_ms - candidate.execution_time_ms) / baseline.execution_time_ms)
            * 100.0,
            2,
        )

    if seq_after > seq_before:
        return VerificationVerdict(
            approved=False,
            speedup_pct=speedup_pct,
            seq_scans_before=seq_before,
            seq_scans_after=seq_after,
            reason="Candidate plan introduced additional sequential scans.",
        )

    if speedup_pct < min_speedup_pct:
        return VerificationVerdict(
            approved=False,
            speedup_pct=speedup_pct,
            seq_scans_before=seq_before,
            seq_scans_after=seq_after,
            reason=f"Speedup ({speedup_pct}%) is below the {min_speedup_pct}% threshold.",
        )

    return VerificationVerdict(
        approved=True,
        speedup_pct=speedup_pct,
        seq_scans_before=seq_before,
        seq_scans_after=seq_after,
        reason=f"Verified {speedup_pct}% latency reduction (Seq Scans: {seq_before} -> {seq_after}).",
    )