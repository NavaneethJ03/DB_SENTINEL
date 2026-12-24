import pytest
from db_sentinel.analyzer import PlanParseError, analyze_explain_plan


def test_healthy_index_scan_plan():
    healthy_plan = [
        {
            "Planning Time": 0.45,
            "Execution Time": 1.12,
            "Plan": {
                "Node Type": "Index Scan",
                "Relation Name": "users",
                "Index Name": "idx_users_email",
                "Plan Rows": 1,
                "Actual Rows": 1,
                "Shared Hit Blocks": 4,
                "Shared Read Blocks": 0,
            },
        }
    ]

    report = analyze_explain_plan(healthy_plan)

    assert report.execution_time_ms == 1.12
    assert report.planning_time_ms == 0.45
    assert report.cache_hit_ratio == 1.0
    assert report.seq_scans == []
    assert report.stats_drift_nodes == []
    assert report.needs_attention is False


def test_detects_seq_scan_stats_drift_and_low_cache_hit():
    slow_plan = [
        {
            "Planning Time": 1.2,
            "Execution Time": 148.5,
            "Plan": {
                "Node Type": "Hash Join",
                "Plan Rows": 500,
                "Actual Rows": 500,
                "Shared Hit Blocks": 100,
                "Shared Read Blocks": 0,
                "Plans": [
                    {
                        "Node Type": "Seq Scan",
                        "Relation Name": "orders",
                        "Filter": "(customer_id = 42)",
                        "Plan Rows": 100,
                        "Actual Rows": 45000,
                        "Shared Hit Blocks": 100,
                        "Shared Read Blocks": 800,
                    }
                ],
            },
        }
    ]

    report = analyze_explain_plan(slow_plan)

    assert len(report.seq_scans) == 1
    assert report.seq_scans[0].table_name == "orders"
    assert report.seq_scans[0].actual_rows == 45000

    assert len(report.stats_drift_nodes) == 1
    assert report.stats_drift_nodes[0].drift_ratio == 450.0

    # Total hits = 200, total reads = 800 -> 200 / 1000 = 0.2
    assert report.cache_hit_ratio == 0.2
    assert report.needs_attention is True


@pytest.mark.parametrize("bad_payload", [[], {}, [{"NoPlanKey": 123}], [{"Plan": "not-a-dict"}]])
def test_invalid_payload_raises_plan_parse_error(bad_payload):
    with pytest.raises(PlanParseError):
        analyze_explain_plan(bad_payload)
        
def test_detects_seq_scan_when_rows_removed_by_filter_exceeds_threshold():
    plan = [
        {
            "Planning Time": 0.2,
            "Execution Time": 31.6,
            "Plan": {
                "Node Type": "Seq Scan",
                "Relation Name": "orders",
                "Filter": "(customer_id = 42)",
                "Plan Rows": 20,
                "Actual Rows": 20,
                "Rows Removed by Filter": 99980,
                "Shared Hit Blocks": 900,
                "Shared Read Blocks": 0,
            },
        }
    ]
    report = analyze_explain_plan(plan)

    assert len(report.seq_scans) == 1
    assert report.seq_scans[0].table_name == "orders"
    assert report.needs_attention is True