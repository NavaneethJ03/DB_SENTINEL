from dataclasses import dataclass
import sqlglot
from sqlglot import exp


@dataclass(frozen=True)
class QueryPredicateProfile:
    table: str
    equality_cols: tuple[str, ...]
    range_or_sort_cols: tuple[str, ...]
    frequency: int = 1


@dataclass(frozen=True)
class CompositeIndexCandidate:
    table: str
    columns: tuple[str, ...]
    covered_queries: int
    ddl: str
    score: float


def extract_predicate_profile(sql: str, frequency: int = 1) -> QueryPredicateProfile | None:
    """Extract equality and range/ORDER BY columns from a single-table SELECT."""
    parsed = sqlglot.parse_one(sql, read="postgres")
    tables = [t.name for t in parsed.find_all(exp.Table) if t.name]
    if len(set(tables)) != 1:
        return None
    table = tables[0]

    eq_cols: list[str] = []
    range_cols: list[str] = []

    where = parsed.find(exp.Where)
    if where:
        for eq in where.find_all(exp.EQ):
            col = eq.find(exp.Column)
            if col and col.name not in eq_cols:
                eq_cols.append(col.name)
        for rng in where.find_all((exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between)):
            col = rng.find(exp.Column)
            if col and col.name not in eq_cols and col.name not in range_cols:
                range_cols.append(col.name)

    order = parsed.find(exp.Order)
    if order:
        for col in order.find_all(exp.Column):
            if col.name not in eq_cols and col.name not in range_cols:
                range_cols.append(col.name)

    if not eq_cols and not range_cols:
        return None

    return QueryPredicateProfile(
        table=table,
        equality_cols=tuple(sorted(eq_cols)),
        range_or_sort_cols=tuple(range_cols),
        frequency=frequency,
    )


def recommend_composite_indexes(
    queries: list[tuple[str, int]],
    write_penalty_per_col: float = 0.25,
) -> list[CompositeIndexCandidate]:
    """
    Recommend minimal composite B-Tree indexes across a weighted workload:
    - Places equality predicates before range/ORDER BY predicates (leftmost prefix rule).
    - Deduplicates covered prefixes (e.g., (customer_id) is covered by (customer_id, created_at)).
    - Applies a small write-amplification penalty per extra index column.
    """
    profiles: list[QueryPredicateProfile] = []
    for sql, freq in queries:
        prof = extract_predicate_profile(sql, frequency=freq)
        if prof is not None:
            profiles.append(prof)

    by_table: dict[str, dict[tuple[str, ...], int]] = {}
    for p in profiles:
        cols = p.equality_cols + p.range_or_sort_cols
        table_map = by_table.setdefault(p.table, {})
        table_map[cols] = table_map.get(cols, 0) + p.frequency

    results: list[CompositeIndexCandidate] = []
    for table, col_counts in by_table.items():
        all_keys = sorted(col_counts.keys(), key=len, reverse=True)
        kept: list[tuple[str, ...]] = []
        for cols in all_keys:
            if not any(existing[: len(cols)] == cols for existing in kept):
                kept.append(cols)

        for cols in kept:
            covered_freq = sum(
                freq
                for other_cols, freq in col_counts.items()
                if cols[: len(other_cols)] == other_cols
            )
            score = round(covered_freq - (write_penalty_per_col * len(cols)), 2)
            idx_name = f"idx_{table}_{'_'.join(cols)}"
            ddl = f"CREATE INDEX {idx_name} ON {table} ({', '.join(cols)})"
            results.append(
                CompositeIndexCandidate(
                    table=table,
                    columns=cols,
                    covered_queries=covered_freq,
                    ddl=ddl,
                    score=score,
                )
            )

    return sorted(results, key=lambda c: c.score, reverse=True)