"""Two-level DuckDB/Parquet warehouse, idempotency, review tables, and rebuild."""

from __future__ import annotations

import hashlib
import shutil
from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd
import pyarrow.parquet as pq

from royal_haven_intel.models import ImportRun


def compute_sha256(path: Path) -> str:
    """Compute the SHA-256 hex digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def archive_raw_file(
    source_path: Path,
    raw_dir: Path,
    source_id: str,
    archive_date: date,
    file_hash: str,
) -> Path:
    """Copy a raw source file unchanged into data/raw/{source_id}/{YYYY-MM-DD}/."""
    target_dir = raw_dir / source_id / archive_date.isoformat()
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / source_path.name

    if target_path.exists():
        existing_hash = compute_sha256(target_path)
        if existing_hash == file_hash:
            return target_path
        target_path = target_dir / f"{file_hash[:8]}_{source_path.name}"

    shutil.copy2(source_path, target_path)
    return target_path


class WarehouseStorage:
    """Local DuckDB warehouse and Parquet snapshot manager (Milestone 1.2)."""

    def __init__(self, db_path: Path, parquet_dir: Path) -> None:
        self.db_path = db_path
        self.parquet_dir = parquet_dir
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.parquet_dir.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> duckdb.DuckDBPyConnection:
        return duckdb.connect(str(self.db_path))

    @staticmethod
    def preview_overlap(
        db_path: Path,
        source_id: str,
        incoming_rows: pd.DataFrame,
        coverage_start: date | None,
        coverage_end: date | None,
    ) -> dict[str, int]:
        """Compare incoming row identities with the warehouse without persistent writes."""
        if not db_path.exists():
            raise FileNotFoundError(f"Warehouse database not found: {db_path}")

        if incoming_rows.empty or coverage_start is None or coverage_end is None:
            return {
                "rows_already_present": 0,
                "new_rows": 0,
                "possible_revisions": 0,
                "coverage_diff_absent": 0,
                "coverage_diff_new": 0,
            }

        with duckdb.connect(str(db_path), read_only=True) as conn:
            conn.register("incoming_overlap_rows", incoming_rows)
            present_row = conn.execute(
                """
                SELECT COUNT(*)
                FROM incoming_overlap_rows incoming
                INNER JOIN transaction_properties existing
                  ON existing.source_id = ?
                 AND existing.row_fingerprint = incoming.row_fingerprint
                 AND existing.occurrence_index = incoming.occurrence_index
                """,
                [source_id],
            ).fetchone()
            new_row = conn.execute(
                """
                SELECT COUNT(*)
                FROM incoming_overlap_rows incoming
                LEFT JOIN transaction_properties existing
                  ON existing.source_id = ?
                 AND existing.row_fingerprint = incoming.row_fingerprint
                 AND existing.occurrence_index = incoming.occurrence_index
                WHERE existing.row_fingerprint IS NULL
                """,
                [source_id],
            ).fetchone()
            prior_row = conn.execute(
                """
                SELECT COUNT(*)
                FROM transaction_properties
                WHERE source_id = ? AND transaction_date BETWEEN ? AND ?
                """,
                [source_id, coverage_start, coverage_end],
            ).fetchone()
            has_prior_overlap = bool(prior_row and int(prior_row[0]) > 0)

            possible_revision_row = conn.execute(
                """
                SELECT COUNT(DISTINCT
                    incoming.row_fingerprint || ':' || incoming.occurrence_index::VARCHAR
                )
                FROM incoming_overlap_rows incoming
                INNER JOIN transaction_properties existing
                  ON existing.source_id = ?
                 AND existing.source_transaction_id = incoming.source_transaction_id
                 AND existing.transaction_type_raw = incoming.transaction_type_raw
                 AND COALESCE(existing.procedure_type_raw, '') =
                     COALESCE(incoming.procedure_type_raw, '')
                 AND existing.area_name = incoming.area_name
                 AND existing.property_type_raw = incoming.property_type_raw
                 AND COALESCE(existing.project_name, '') = incoming.project_name
                 AND COALESCE(existing.rooms_raw, '') = incoming.rooms_raw
                WHERE existing.row_fingerprint != incoming.row_fingerprint
                  AND (
                    existing.transaction_value_aed != incoming.transaction_value_aed
                    OR COALESCE(existing.procedure_area_sqm, -1) !=
                       COALESCE(incoming.procedure_area_sqm, -1)
                    OR COALESCE(existing.actual_area_sqm, -1) !=
                       COALESCE(incoming.actual_area_sqm, -1)
                  )
                  AND NOT EXISTS (
                    SELECT 1
                    FROM transaction_properties present
                    WHERE present.source_id = ?
                      AND present.row_fingerprint = incoming.row_fingerprint
                      AND present.occurrence_index = incoming.occurrence_index
                  )
                """,
                [source_id, source_id],
            ).fetchone()
            absent_row = conn.execute(
                """
                SELECT COUNT(*)
                FROM transaction_properties existing
                LEFT JOIN incoming_overlap_rows incoming
                  ON existing.row_fingerprint = incoming.row_fingerprint
                 AND existing.occurrence_index = incoming.occurrence_index
                WHERE existing.source_id = ?
                  AND existing.transaction_date BETWEEN ? AND ?
                  AND incoming.row_fingerprint IS NULL
                """,
                [source_id, coverage_start, coverage_end],
            ).fetchone()

        return {
            "rows_already_present": int(present_row[0]) if present_row else 0,
            "new_rows": int(new_row[0]) if new_row else 0,
            "possible_revisions": int(possible_revision_row[0]) if possible_revision_row else 0,
            "coverage_diff_absent": (
                int(absent_row[0]) if has_prior_overlap and absent_row else 0
            ),
            "coverage_diff_new": int(new_row[0]) if has_prior_overlap and new_row else 0,
        }

    def _init_schema(self) -> None:
        with self._connect() as conn:
            existing_review_table = conn.execute(
                """
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = 'main' AND table_name = 'review_event_inconsistent'
                """
            ).fetchone()
            if existing_review_table is not None:
                review_columns = {
                    row[0]
                    for row in conn.execute(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name = 'review_event_inconsistent'"
                    ).fetchall()
                }
                if "inconsistency_type" not in review_columns:
                    legacy_table = conn.execute(
                        """
                        SELECT table_name
                        FROM information_schema.tables
                        WHERE table_schema = 'main'
                          AND table_name = 'review_event_inconsistent_legacy'
                        """
                    ).fetchone()
                    if legacy_table is None:
                        conn.execute(
                            "ALTER TABLE review_event_inconsistent "
                            "RENAME TO review_event_inconsistent_legacy"
                        )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS import_runs (
                    run_id VARCHAR PRIMARY KEY,
                    source_id VARCHAR NOT NULL,
                    file_name VARCHAR NOT NULL,
                    file_hash VARCHAR NOT NULL,
                    raw_archive_path VARCHAR NOT NULL,
                    imported_at_utc TIMESTAMP WITH TIME ZONE NOT NULL,
                    coverage_start DATE,
                    coverage_end DATE,
                    row_count_raw INTEGER NOT NULL,
                    row_count_accepted INTEGER NOT NULL,
                    row_count_rejected INTEGER NOT NULL,
                    new_property_records INTEGER NOT NULL,
                    new_events INTEGER NOT NULL,
                    possible_revisions_count INTEGER NOT NULL,
                    coverage_diff_absent_count INTEGER NOT NULL,
                    coverage_diff_new_count INTEGER NOT NULL,
                    schema_version VARCHAR NOT NULL,
                    status VARCHAR NOT NULL,
                    notes VARCHAR
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS transaction_properties (
                    row_fingerprint VARCHAR NOT NULL,
                    occurrence_index BIGINT NOT NULL,
                    event_key VARCHAR NOT NULL,
                    source_transaction_id VARCHAR NOT NULL,
                    transaction_datetime TIMESTAMP NOT NULL,
                    transaction_date DATE NOT NULL,
                    transaction_type_raw VARCHAR NOT NULL,
                    transaction_class VARCHAR NOT NULL,
                    procedure_type_raw VARCHAR,
                    development_status_raw VARCHAR,
                    development_status VARCHAR NOT NULL,
                    ownership_type_raw VARCHAR,
                    usage_raw VARCHAR,
                    area_name VARCHAR NOT NULL,
                    property_type_raw VARCHAR NOT NULL,
                    property_sub_type_raw VARCHAR,
                    transaction_value_aed DOUBLE NOT NULL,
                    procedure_area_sqm DOUBLE,
                    actual_area_sqm DOUBLE,
                    area_agreement_flag VARCHAR NOT NULL,
                    area_ratio DOUBLE,
                    review_flag VARCHAR,
                    price_per_sqft DOUBLE,
                    price_per_sqft_reason VARCHAR,
                    rooms_raw VARCHAR,
                    parking_raw VARCHAR,
                    nearest_metro VARCHAR,
                    nearest_mall VARCHAR,
                    nearest_landmark VARCHAR,
                    total_buyer_raw VARCHAR,
                    total_seller_raw VARCHAR,
                    master_project_name VARCHAR,
                    project_name VARCHAR,
                    raw_extra VARCHAR NOT NULL,
                    source_file_hash VARCHAR NOT NULL,
                    source_file_name VARCHAR NOT NULL,
                    source_row_number BIGINT NOT NULL,
                    source_id VARCHAR NOT NULL,
                    import_run_id VARCHAR NOT NULL,
                    extracted_at_utc TIMESTAMP WITH TIME ZONE NOT NULL,
                    is_synthetic BOOLEAN NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS transaction_events (
                    source_id VARCHAR NOT NULL,
                    event_key VARCHAR NOT NULL,
                    source_transaction_id VARCHAR NOT NULL,
                    transaction_type_raw VARCHAR NOT NULL,
                    transaction_class VARCHAR NOT NULL,
                    procedure_type_raw VARCHAR,
                    transaction_datetime TIMESTAMP NOT NULL,
                    transaction_date DATE NOT NULL,
                    property_record_count BIGINT NOT NULL,
                    multi_property_event BOOLEAN NOT NULL,
                    event_value_aed DOUBLE,
                    event_value_status VARCHAR NOT NULL,
                    is_synthetic BOOLEAN NOT NULL
                );
                """
            )
            conn.execute(
                "ALTER TABLE transaction_properties "
                "ADD COLUMN IF NOT EXISTS source_file_name VARCHAR"
            )
            conn.execute(
                "UPDATE transaction_properties SET source_file_name = '' "
                "WHERE source_file_name IS NULL"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS review_event_inconsistent (
                    import_run_id VARCHAR NOT NULL,
                    source_id VARCHAR NOT NULL,
                    source_transaction_id VARCHAR NOT NULL,
                    event_key VARCHAR NOT NULL,
                    inconsistency_type VARCHAR NOT NULL,
                    transaction_type_raw VARCHAR NOT NULL,
                    procedure_type_raw VARCHAR,
                    transaction_date DATE NOT NULL,
                    row_fingerprint VARCHAR NOT NULL,
                    occurrence_index BIGINT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS review_linked_cross_group_events (
                    import_run_id VARCHAR NOT NULL,
                    source_id VARCHAR NOT NULL,
                    source_transaction_id VARCHAR NOT NULL,
                    procedure_type_raw VARCHAR NOT NULL,
                    sales_event_key VARCHAR NOT NULL,
                    mortgage_event_key VARCHAR NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS review_possible_revisions (
                    import_run_id VARCHAR NOT NULL,
                    source_id VARCHAR NOT NULL,
                    source_transaction_id VARCHAR NOT NULL,
                    transaction_type_raw VARCHAR NOT NULL,
                    procedure_type_raw VARCHAR,
                    area_name VARCHAR NOT NULL,
                    property_type_raw VARCHAR NOT NULL,
                    existing_row_fingerprint VARCHAR NOT NULL,
                    incoming_row_fingerprint VARCHAR NOT NULL,
                    existing_value_aed DOUBLE NOT NULL,
                    incoming_value_aed DOUBLE NOT NULL,
                    existing_procedure_area_sqm DOUBLE,
                    incoming_procedure_area_sqm DOUBLE,
                    existing_actual_area_sqm DOUBLE,
                    incoming_actual_area_sqm DOUBLE
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS review_extreme_area_ratios (
                    import_run_id VARCHAR NOT NULL,
                    source_id VARCHAR NOT NULL,
                    row_fingerprint VARCHAR NOT NULL,
                    occurrence_index BIGINT NOT NULL,
                    source_transaction_id VARCHAR NOT NULL,
                    transaction_type_raw VARCHAR NOT NULL,
                    procedure_area_sqm DOUBLE,
                    actual_area_sqm DOUBLE,
                    area_ratio DOUBLE
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS review_coverage_diff (
                    import_run_id VARCHAR NOT NULL,
                    source_id VARCHAR NOT NULL,
                    diff_type VARCHAR NOT NULL,
                    row_fingerprint VARCHAR NOT NULL,
                    occurrence_index BIGINT NOT NULL,
                    transaction_date DATE NOT NULL
                );
                """
            )

    def has_completed_hash(self, file_hash: str, source_id: str) -> ImportRun | None:
        """Return the prior completed ImportRun if (source_id, file_hash) was already imported."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    run_id, source_id, file_name, file_hash, raw_archive_path,
                    imported_at_utc, coverage_start, coverage_end,
                    row_count_raw, row_count_accepted, row_count_rejected,
                    new_property_records, new_events, possible_revisions_count,
                    coverage_diff_absent_count, coverage_diff_new_count,
                    schema_version, status, notes
                FROM import_runs
                WHERE source_id = ? AND file_hash = ? AND status = 'completed'
                ORDER BY imported_at_utc DESC
                LIMIT 1
                """,
                [source_id, file_hash],
            ).fetchone()

        if row is None:
            return None

        return ImportRun(
            run_id=row[0],
            source_id=row[1],
            file_name=row[2],
            file_hash=row[3],
            raw_archive_path=row[4],
            imported_at_utc=row[5],
            coverage_start=row[6],
            coverage_end=row[7],
            row_count_raw=row[8],
            row_count_accepted=row[9],
            row_count_rejected=row[10],
            new_property_records=row[11],
            new_events=row[12],
            possible_revisions_count=row[13],
            coverage_diff_absent_count=row[14],
            coverage_diff_new_count=row[15],
            schema_version=row[16],
            status=row[17],
            notes=row[18] or "",
        )

    def record_skipped_run(self, run: ImportRun) -> None:
        """Log a skipped or empty import attempt in import_runs."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO import_runs VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                [
                    run.run_id,
                    run.source_id,
                    run.file_name,
                    run.file_hash,
                    run.raw_archive_path,
                    run.imported_at_utc,
                    run.coverage_start,
                    run.coverage_end,
                    run.row_count_raw,
                    run.row_count_accepted,
                    run.row_count_rejected,
                    run.new_property_records,
                    run.new_events,
                    run.possible_revisions_count,
                    run.coverage_diff_absent_count,
                    run.coverage_diff_new_count,
                    run.schema_version,
                    run.status,
                    run.notes,
                ],
            )

    def write_import_batch(
        self,
        run: ImportRun,
        props_df: pd.DataFrame,
        procedure_mapping_approved: bool,
    ) -> dict[str, Any]:
        """Load vectorised batch into DuckDB, update events & review tables, write Parquet."""
        parquet_path: str | None = None

        with self._connect() as conn:
            conn.execute("BEGIN TRANSACTION")
            try:
                conn.register("incoming_props", props_df)

                # 1. Check whether prior records exist in this date range (coverage_diff)
                prior_in_range = conn.execute(
                    """
                    SELECT COUNT(*)
                    FROM transaction_properties
                    WHERE source_id = ?
                      AND transaction_date BETWEEN ? AND ?
                    """,
                    [run.source_id, run.coverage_start, run.coverage_end],
                ).fetchone()
                has_prior_overlap = (prior_in_range is not None) and (int(prior_in_range[0]) > 0)

                cov_absent_count = 0
                cov_new_count = 0
                if has_prior_overlap:
                    # Absent from new file (were in warehouse in date range, missing in incoming)
                    conn.execute(
                        """
                        INSERT INTO review_coverage_diff
                        SELECT
                            ?, ?, 'absent_from_new_file',
                            tp.row_fingerprint, tp.occurrence_index, tp.transaction_date
                        FROM transaction_properties tp
                        LEFT JOIN incoming_props inc
                          ON tp.row_fingerprint = inc.row_fingerprint
                         AND tp.occurrence_index = inc.occurrence_index
                        WHERE tp.source_id = ?
                          AND tp.transaction_date BETWEEN ? AND ?
                          AND inc.row_fingerprint IS NULL
                        """,
                        [
                            run.run_id,
                            run.source_id,
                            run.source_id,
                            run.coverage_start,
                            run.coverage_end,
                        ],
                    )
                    cov_absent_res = conn.execute(
                        "SELECT COUNT(*) FROM review_coverage_diff "
                        "WHERE import_run_id = ? AND diff_type = 'absent_from_new_file'",
                        [run.run_id],
                    ).fetchone()
                    cov_absent_count = int(cov_absent_res[0]) if cov_absent_res else 0

                    # New in overlapping range (in incoming, not in warehouse)
                    conn.execute(
                        """
                        INSERT INTO review_coverage_diff
                        SELECT
                            ?, ?, 'new_in_overlapping_range',
                            inc.row_fingerprint, inc.occurrence_index, inc.transaction_date
                        FROM incoming_props inc
                        LEFT JOIN transaction_properties tp
                          ON tp.source_id = ?
                         AND tp.row_fingerprint = inc.row_fingerprint
                         AND tp.occurrence_index = inc.occurrence_index
                        WHERE tp.row_fingerprint IS NULL
                        """,
                        [run.run_id, run.source_id, run.source_id],
                    )
                    cov_new_res = conn.execute(
                        "SELECT COUNT(*) FROM review_coverage_diff "
                        "WHERE import_run_id = ? AND diff_type = 'new_in_overlapping_range'",
                        [run.run_id],
                    ).fetchone()
                    cov_new_count = int(cov_new_res[0]) if cov_new_res else 0

                # 2. Identify truly new record identities (row_fingerprint, occurrence_index)
                conn.execute(
                    """
                    CREATE OR REPLACE TEMP TABLE new_props_stage AS
                    SELECT inc.*
                    FROM incoming_props inc
                    LEFT JOIN transaction_properties tp
                      ON tp.source_id = ?
                     AND tp.row_fingerprint = inc.row_fingerprint
                     AND tp.occurrence_index = inc.occurrence_index
                    WHERE tp.row_fingerprint IS NULL
                    """,
                    [run.source_id],
                )
                new_props_res = conn.execute("SELECT COUNT(*) FROM new_props_stage").fetchone()
                new_props_count = int(new_props_res[0]) if new_props_res else 0

                # 3. Flag possible_revisions (do NOT auto-supersede)
                conn.execute(
                    """
                    INSERT INTO review_possible_revisions
                    SELECT DISTINCT
                        ?, ?,
                        inc.source_transaction_id,
                        inc.transaction_type_raw,
                        inc.procedure_type_raw,
                        inc.area_name,
                        inc.property_type_raw,
                        tp.row_fingerprint,
                        inc.row_fingerprint,
                        tp.transaction_value_aed,
                        inc.transaction_value_aed,
                        tp.procedure_area_sqm,
                        inc.procedure_area_sqm,
                        tp.actual_area_sqm,
                        inc.actual_area_sqm
                    FROM new_props_stage inc
                    INNER JOIN transaction_properties tp
                      ON tp.source_id = ?
                     AND tp.source_transaction_id = inc.source_transaction_id
                     AND tp.transaction_type_raw = inc.transaction_type_raw
                     AND COALESCE(tp.procedure_type_raw, '') = COALESCE(inc.procedure_type_raw, '')
                     AND tp.area_name = inc.area_name
                     AND tp.property_type_raw = inc.property_type_raw
                     AND COALESCE(tp.project_name, '') = COALESCE(inc.project_name, '')
                     AND COALESCE(tp.rooms_raw, '') = COALESCE(inc.rooms_raw, '')
                    WHERE tp.row_fingerprint != inc.row_fingerprint
                      AND (
                        tp.transaction_value_aed != inc.transaction_value_aed
                        OR COALESCE(tp.procedure_area_sqm, -1)
                        != COALESCE(inc.procedure_area_sqm, -1)
                        OR COALESCE(tp.actual_area_sqm, -1) != COALESCE(inc.actual_area_sqm, -1)
                      )
                    """,
                    [run.run_id, run.source_id, run.source_id],
                )
                rev_res = conn.execute(
                    "SELECT COUNT(*) FROM review_possible_revisions WHERE import_run_id = ?",
                    [run.run_id],
                ).fetchone()
                possible_revisions_count = int(rev_res[0]) if rev_res else 0

                # 4. Insert new property records
                if new_props_count > 0:
                    conn.execute(
                        "INSERT INTO transaction_properties BY NAME "
                        "SELECT * FROM new_props_stage"
                    )

                    # Extreme area ratios review table
                    conn.execute(
                        """
                        INSERT INTO review_extreme_area_ratios
                        SELECT
                            import_run_id, source_id, row_fingerprint, occurrence_index,
                            source_transaction_id, transaction_type_raw,
                            procedure_area_sqm, actual_area_sqm, area_ratio
                        FROM new_props_stage
                        WHERE review_flag = 'extreme_area_ratio'
                        """
                    )

                # 5. Reclassify source-wide event inconsistencies and linked lease-to-own pairs.
                conn.execute(
                    "DELETE FROM review_event_inconsistent WHERE source_id = ?",
                    [run.source_id],
                )
                conn.execute(
                    """
                    INSERT INTO review_event_inconsistent
                    WITH candidate_events AS (
                        SELECT
                            *,
                            COUNT(DISTINCT transaction_date) OVER (
                                PARTITION BY source_id, source_transaction_id,
                                    transaction_type_raw, COALESCE(procedure_type_raw, '')
                            ) AS event_date_count,
                            COUNT(DISTINCT COALESCE(procedure_type_raw, '')) OVER (
                                PARTITION BY source_id, source_transaction_id,
                                    transaction_type_raw
                            ) AS candidate_procedure_count
                        FROM transaction_properties
                        WHERE source_id = ?
                    )
                    SELECT
                        ?, source_id, source_transaction_id, event_key,
                        CASE
                            WHEN event_date_count > 1 AND candidate_procedure_count > 1
                                THEN 'date_and_procedure_disagreement'
                            WHEN event_date_count > 1 THEN 'date_disagreement_within_event'
                            ELSE 'procedure_disagreement_at_candidate_event_level'
                        END,
                        transaction_type_raw, procedure_type_raw, transaction_date,
                        row_fingerprint, occurrence_index
                    FROM candidate_events
                    WHERE event_date_count > 1 OR candidate_procedure_count > 1
                    """,
                    [run.source_id, run.run_id],
                )

                conn.execute(
                    "DELETE FROM review_linked_cross_group_events WHERE source_id = ?",
                    [run.source_id],
                )
                conn.execute(
                    """
                    INSERT INTO review_linked_cross_group_events
                    SELECT
                        ?, source_id, source_transaction_id, procedure_type_raw,
                        MIN(CASE WHEN transaction_type_raw = 'Sales' THEN event_key END),
                        MIN(CASE WHEN transaction_type_raw = 'Mortgage' THEN event_key END)
                    FROM transaction_properties
                    WHERE source_id = ?
                      AND lower(COALESCE(procedure_type_raw, '')) LIKE '%lease to own%'
                    GROUP BY source_id, source_transaction_id, procedure_type_raw
                    HAVING COUNT(DISTINCT CASE
                        WHEN transaction_type_raw IN ('Sales', 'Mortgage')
                        THEN transaction_type_raw
                    END) = 2
                    """,
                    [run.run_id, run.source_id],
                )
                inconsistent_count_row = conn.execute(
                    "SELECT COUNT(*) FROM review_event_inconsistent WHERE import_run_id = ?",
                    [run.run_id],
                ).fetchone()
                event_inconsistent_count = (
                    int(inconsistent_count_row[0]) if inconsistent_count_row else 0
                )
                linked_count_row = conn.execute(
                    "SELECT COUNT(*) FROM review_linked_cross_group_events "
                    "WHERE import_run_id = ?",
                    [run.run_id],
                ).fetchone()
                linked_cross_group_events_count = (
                    int(linked_count_row[0]) if linked_count_row else 0
                )

                # 6. Rebuild transaction_events for this source_id from transaction_properties
                events_before_res = conn.execute(
                    "SELECT COUNT(*) FROM transaction_events WHERE source_id = ?",
                    [run.source_id],
                ).fetchone()
                events_before = int(events_before_res[0]) if events_before_res else 0

                conn.execute(
                    "DELETE FROM transaction_events WHERE source_id = ?", [run.source_id]
                )
                conn.execute(
                    """
                    INSERT INTO transaction_events
                    SELECT
                        source_id,
                        event_key,
                        MIN(source_transaction_id) AS source_transaction_id,
                        MIN(transaction_type_raw) AS transaction_type_raw,
                        MIN(transaction_class) AS transaction_class,
                        MIN(procedure_type_raw) AS procedure_type_raw,
                        MIN(transaction_datetime) AS transaction_datetime,
                        MIN(transaction_date) AS transaction_date,
                        COUNT(*) AS property_record_count,
                        (COUNT(*) > 1) AS multi_property_event,
                        CASE
                            WHEN COUNT(*) = 1 AND ? THEN MIN(transaction_value_aed)
                            ELSE NULL
                        END AS event_value_aed,
                        CASE
                            WHEN COUNT(*) > 1 THEN 'unknown_multi_property'
                            WHEN NOT ? THEN 'procedure_mapping_unapproved'
                            ELSE 'single_property'
                        END AS event_value_status,
                        BOOL_OR(is_synthetic) AS is_synthetic
                    FROM transaction_properties
                    WHERE source_id = ?
                    GROUP BY source_id, event_key
                    """,
                    [procedure_mapping_approved, procedure_mapping_approved, run.source_id],
                )
                events_after_res = conn.execute(
                    "SELECT COUNT(*) FROM transaction_events WHERE source_id = ?",
                    [run.source_id],
                ).fetchone()
                events_after = int(events_after_res[0]) if events_after_res else 0
                new_events_count = max(0, events_after - events_before)

                # 7. Write Parquet snapshots for new properties and current events
                if new_props_count > 0:
                    run_parquet_dir = self.parquet_dir / run.source_id
                    run_parquet_dir.mkdir(parents=True, exist_ok=True)
                    new_arrow = conn.execute("SELECT * FROM new_props_stage").arrow().read_all()
                    out_file = run_parquet_dir / f"{run.run_id}_properties.parquet"
                    pq.write_table(new_arrow, out_file)
                    parquet_path = str(out_file)

                    events_arrow = (
                        conn.execute(
                            "SELECT * FROM transaction_events WHERE source_id = ?", [run.source_id]
                        )
                        .arrow()
                        .read_all()
                    )
                    pq.write_table(
                        events_arrow,
                        run_parquet_dir / "transaction_events.parquet",
                    )

                # 8. Log import run
                conn.execute(
                    """
                    INSERT INTO import_runs VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                    )
                    """,
                    [
                        run.run_id,
                        run.source_id,
                        run.file_name,
                        run.file_hash,
                        run.raw_archive_path,
                        run.imported_at_utc,
                        run.coverage_start,
                        run.coverage_end,
                        run.row_count_raw,
                        run.row_count_accepted,
                        run.row_count_rejected,
                        new_props_count,
                        new_events_count,
                        possible_revisions_count,
                        cov_absent_count,
                        cov_new_count,
                        run.schema_version,
                        run.status,
                        run.notes,
                    ],
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return {
            "new_property_records": new_props_count,
            "new_events": new_events_count,
            "possible_revisions_count": possible_revisions_count,
            "coverage_diff_absent_count": cov_absent_count,
            "coverage_diff_new_count": cov_new_count,
            "event_inconsistent_count": event_inconsistent_count,
            "linked_cross_group_events_count": linked_cross_group_events_count,
            "parquet_path": parquet_path,
        }

    def get_sales_volume_metrics(self, include_synthetic: bool = False) -> dict[str, int]:
        """Return separate sale_events and sale_property_records counts (never mixed)."""
        syn_clause = "" if include_synthetic else "AND is_synthetic = FALSE"
        with self._connect() as conn:
            ev = conn.execute(
                f"SELECT COUNT(*) FROM transaction_events "
                f"WHERE transaction_class = 'sale' {syn_clause}"
            ).fetchone()
            pr = conn.execute(
                f"SELECT COUNT(*) FROM transaction_properties "
                f"WHERE transaction_class = 'sale' {syn_clause}"
            ).fetchone()
        return {
            "sale_events": int(ev[0]) if ev else 0,
            "sale_property_records": int(pr[0]) if pr else 0,
        }

    def query_sale_price_per_sqft(
        self,
        property_type: str,
        include_synthetic: bool = False,
        procedure_mapping_approved: bool = False,
    ) -> list[dict[str, Any]]:
        """Query AED/sqft enforcing sales-only and explicit property_type filter."""
        if not property_type or not property_type.strip():
            raise ValueError("Explicit property_type filter is required for AED/sqft queries.")
        if not procedure_mapping_approved:
            raise ValueError(
                "AED/sqft query blocked: procedure mapping status is not explicitly APPROVED."
            )

        syn_clause = "" if include_synthetic else "AND is_synthetic = FALSE"
        with self._connect() as conn:
            cursor = conn.execute(
                f"""
                SELECT
                    row_fingerprint,
                    occurrence_index,
                    event_key,
                    area_name,
                    property_type_raw,
                    development_status,
                    transaction_value_aed,
                    procedure_area_sqm,
                    price_per_sqft
                FROM transaction_properties
                WHERE transaction_class = 'sale'
                  AND property_type_raw = ?
                  AND price_per_sqft IS NOT NULL
                  {syn_clause}
                """,
                [property_type],
            )
            cols = [desc[0] for desc in cursor.description]
            return [dict(zip(cols, row, strict=True)) for row in cursor.fetchall()]

    def get_status(self) -> dict[str, Any]:
        """Return warehouse summary counts across both levels and all review tables."""
        with self._connect() as conn:
            runs = conn.execute("SELECT COUNT(*) FROM import_runs").fetchone()
            source_rows = conn.execute(
                """
                SELECT COALESCE(SUM(row_count_accepted), 0)
                FROM import_runs
                WHERE status = 'completed'
                """
            ).fetchone()
            props = conn.execute(
                """
                SELECT
                    COUNT(*) AS property_records,
                    COALESCE(SUM(CASE WHEN is_synthetic THEN 1 ELSE 0 END), 0) AS synthetic_rows
                FROM transaction_properties
                """
            ).fetchone()
            events = conn.execute(
                """
                SELECT
                    COUNT(*) AS event_count,
                    COALESCE(SUM(CASE WHEN multi_property_event THEN 1 ELSE 0 END), 0)
                        AS multi_property_events
                FROM transaction_events
                """
            ).fetchone()
            r_inc = conn.execute("SELECT COUNT(*) FROM review_event_inconsistent").fetchone()
            r_linked = conn.execute(
                "SELECT COUNT(*) FROM review_linked_cross_group_events"
            ).fetchone()
            r_rev = conn.execute("SELECT COUNT(*) FROM review_possible_revisions").fetchone()
            r_ext = conn.execute("SELECT COUNT(*) FROM review_extreme_area_ratios").fetchone()
            r_cov = conn.execute("SELECT COUNT(*) FROM review_coverage_diff").fetchone()

        return {
            "import_runs": int(runs[0]) if runs else 0,
            "source_rows": int(source_rows[0]) if source_rows else 0,
            "transaction_events": int(events[0]) if events else 0,
            "multi_property_events": int(events[1]) if events else 0,
            "transaction_properties": int(props[0]) if props else 0,
            "synthetic_rows": int(props[1]) if props else 0,
            "review_event_inconsistent": int(r_inc[0]) if r_inc else 0,
            "review_linked_cross_group_events": int(r_linked[0]) if r_linked else 0,
            "review_possible_revisions": int(r_rev[0]) if r_rev else 0,
            "review_extreme_area_ratios": int(r_ext[0]) if r_ext else 0,
            "review_coverage_diff": int(r_cov[0]) if r_cov else 0,
        }
