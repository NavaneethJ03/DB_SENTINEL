import pytest
from db_sentinel.models import PlanAnalysisReport, SeqScanFinding
from db_sentinel.verifier import (
    UnsafeDDLError,
    validate_safe_index_ddl,
    verify_index_candidate,
)


@pytest.mark.parametrize(
    "valid_ddl",
    [
        "CREATE INDEX idx_orders_customer_id ON orders(customer_id);",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email ON users (email)",
        "create index idx_composite on events(tenant_id, created_at desc);",
    ],
)
def test_accepts_valid_create_index_ddl(valid_ddl):
    assert validate_safe_index_ddl(valid_ddl) == valid_ddl.strip()


@pytest.mark.parametrize(
    "malicious_ddl",
    [
        "",
        "   ",
        "DROP TABLE orders;",
        "CREATE INDEX idx_ok ON orders(id); DROP TABLE orders;",
        "DELETE FROM orders WHERE id = 1;",
        "ALTER TABLE orders DROP COLUMN customer_id;",
        "SELECT * FROM orders;",
    ],
)
def test_rejects_unsafe_or_chained_ddl(malicious_ddl):
    with pytest.raises(UnsafeDDLError):
        validate_safe_index_ddl(malicious_ddl)


def _build_report(exec_ms: float, seq_tables: list[str]) -> PlanAnalysisReport:
    scans = [SeqScanFinding(table_name=t, actual_rows=25000) for t in seq_tables]
    return PlanAnalysisReport(
        execution_time_ms=exec_ms,
        planning_time_ms=0.5,
        shared_hit_blocks=500,
        shared_read_blocks=100,
        cache_hit_ratio=0.8333,
        seq_scans=scans,
    )


def test_approves_index_with_significant_speedup():
    baseline = _build_report(exec_ms=200.0, seq_tables=["orders"])
    candidate = _build_report(exec_ms=15.0, seq_tables=[])

    verdict = verify_index_candidate(baseline, candidate, min_speedup_pct=20.0)

    assert verdict.approved is True
    assert verdict.speedup_pct == 92.5
    assert verdict.seq_scans_before == 1
    assert verdict.seq_scans_after == 0


def test_rejects_index_below_speedup_threshold():
    baseline = _build_report(exec_ms=100.0, seq_tables=["orders"])
    candidate = _build_report(exec_ms=92.0, seq_tables=["orders"])

    verdict = verify_index_candidate(baseline, candidate, min_speedup_pct=20.0)

    assert verdict.approved is False
    assert verdict.speedup_pct == 8.0
    assert "below the 20.0% threshold" in verdict.reason