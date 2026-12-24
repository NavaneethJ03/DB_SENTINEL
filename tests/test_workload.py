import pytest

from db_sentinel.workload import (
    CompositeIndexCandidate,
    QueryPredicateProfile,
    extract_predicate_profile,
    recommend_composite_indexes,
)


class TestExtractPredicateProfile:
    def test_equality_and_order_by_separation(self) -> None:
        sql = "SELECT * FROM orders WHERE customer_id = 42 AND status = 'PAID' ORDER BY created_at DESC;"
        profile = extract_predicate_profile(sql, frequency=5)

        assert profile is not None
        assert profile.table == "orders"
        # Equality columns come first and are sorted alphabetically for canonical grouping
        assert profile.equality_cols == ("customer_id", "status")
        assert profile.range_or_sort_cols == ("created_at",)
        assert profile.frequency == 5

    def test_range_predicate_placed_after_equality(self) -> None:
        sql = "SELECT * FROM orders WHERE customer_id = 42 AND created_at >= '2026-01-01';"
        profile = extract_predicate_profile(sql, frequency=3)

        assert profile is not None
        assert profile.table == "orders"
        assert profile.equality_cols == ("customer_id",)
        assert profile.range_or_sort_cols == ("created_at",)
        assert profile.frequency == 3

    def test_ignores_duplicate_column_in_range_and_order_by(self) -> None:
        sql = (
            "SELECT * FROM orders "
            "WHERE customer_id = 42 AND created_at > '2026-01-01' "
            "ORDER BY created_at DESC;"
        )
        profile = extract_predicate_profile(sql, frequency=2)

        assert profile is not None
        assert profile.equality_cols == ("customer_id",)
        assert profile.range_or_sort_cols == ("created_at",)

    def test_returns_none_for_multi_table_join(self) -> None:
        sql = (
            "SELECT * FROM orders o "
            "JOIN customers c ON o.customer_id = c.id "
            "WHERE c.region = 'IN';"
        )
        assert extract_predicate_profile(sql) is None

    def test_returns_none_when_no_predicates_or_order_by(self) -> None:
        sql = "SELECT * FROM orders LIMIT 100;"
        assert extract_predicate_profile(sql) is None


class TestRecommendCompositeIndexes:
    def test_deduplicates_strict_prefix_and_sums_frequency(self) -> None:
        workload = [
            ("SELECT * FROM orders WHERE customer_id = 42;", 10),
            ("SELECT * FROM orders WHERE customer_id = 42 ORDER BY created_at DESC;", 5),
        ]
        recs = recommend_composite_indexes(workload, write_penalty_per_col=0.25)

        assert len(recs) == 1
        rec = recs[0]
        assert isinstance(rec, CompositeIndexCandidate)
        assert rec.table == "orders"
        assert rec.columns == ("customer_id", "created_at")
        assert rec.covered_queries == 15
        # score = 15 - (0.25 * 2) = 14.5
        assert rec.score == 14.5
        assert rec.ddl == "CREATE INDEX idx_orders_customer_id_created_at ON orders (customer_id, created_at)"

    def test_keeps_non_prefix_columns_separate_and_ranks_by_score(self) -> None:
        workload = [
            ("SELECT * FROM orders WHERE status = 'PENDING';", 20),
            ("SELECT * FROM orders WHERE customer_id = 42 ORDER BY created_at DESC;", 5),
        ]
        recs = recommend_composite_indexes(workload, write_penalty_per_col=0.25)

        assert len(recs) == 2
        assert recs[0].columns == ("status",)
        assert recs[0].score == 19.75  # 20 - 0.25
        assert recs[1].columns == ("customer_id", "created_at")
        assert recs[1].score == 4.5  # 5 - 0.50

    def test_handles_multiple_tables_independently(self) -> None:
        workload = [
            ("SELECT * FROM orders WHERE customer_id = 42;", 8),
            ("SELECT * FROM payments WHERE order_id = 99;", 12),
        ]
        recs = recommend_composite_indexes(workload)

        assert len(recs) == 2
        assert recs[0].table == "payments"
        assert recs[1].table == "orders"

    def test_empty_or_unindexable_workload_returns_empty_list(self) -> None:
        workload = [
            ("SELECT * FROM orders;", 50),
            ("SELECT * FROM orders o JOIN customers c ON o.customer_id = c.id;", 10),
        ]
        assert recommend_composite_indexes(workload) == []