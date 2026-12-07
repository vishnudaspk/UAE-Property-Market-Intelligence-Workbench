"""Immutable raw-file archival, SHA-256 manifest, and DuckDB + Parquet storage."""

from __future__ import annotations

import hashlib
import shutil
from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from royal_haven_intel.models import ImportRun, TransactionRow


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
    """Local DuckDB warehouse and Parquet snapshot manager."""

    def __init__(self, db_path: Path, parquet_dir: Path) -> None:
        self.db_path = db_path
        self.parquet_dir = parquet_dir
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.parquet_dir.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> duckdb.DuckDBPyConnection:
        return duckdb.connect(str(self.db_path))

    def _init_schema(self) -> None:
        with self._connect() as conn:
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
                    superseded_rows INTEGER NOT NULL,
                    schema_version VARCHAR NOT NULL,
                    status VARCHAR NOT NULL,
                    notes VARCHAR
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS transactions (
                    source_transaction_id VARCHAR NOT NULL,
                    transaction_date DATE NOT NULL,
                    transaction_type_raw VARCHAR NOT NULL,
                    transaction_sub_type_raw VARCHAR,
                    registration_type_raw VARCHAR,
                    transaction_class VARCHAR NOT NULL,
                    area_name VARCHAR NOT NULL,
                    project_name VARCHAR,
                    master_project_name VARCHAR,
                    property_type_raw VARCHAR NOT NULL,
                    property_sub_type_raw VARCHAR,
                    amount_aed DOUBLE NOT NULL,
                    transaction_size_sqm DOUBLE,
                    property_size_sqm DOUBLE,
                    chosen_area_sqm DOUBLE NOT NULL,
                    chosen_area_sqft DOUBLE NOT NULL,
                    price_per_sqft DOUBLE NOT NULL,
                    rooms_raw VARCHAR,
                    nearby_landmarks VARCHAR,
                    source_id VARCHAR NOT NULL,
                    import_run_id VARCHAR NOT NULL,
                    extracted_at_utc TIMESTAMP WITH TIME ZONE NOT NULL,
                    is_synthetic BOOLEAN NOT NULL,
                    is_current BOOLEAN NOT NULL,
                    superseded_by_run_id VARCHAR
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
                    superseded_rows, schema_version, status, notes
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
            superseded_rows=row[11],
            schema_version=row[12],
            status=row[13],
            notes=row[14] or "",
        )

    def record_skipped_run(self, run: ImportRun) -> None:
        """Log a skipped duplicate import attempt in import_runs."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO import_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    run.superseded_rows,
                    run.schema_version,
                    run.status,
                    run.notes,
                ],
            )

    def write_import_batch(
        self,
        run: ImportRun,
        rows: list[TransactionRow],
    ) -> tuple[int, str | None]:
        """Supersede overlapping current rows, insert new rows, and write Parquet snapshot."""
        superseded_count = 0
        parquet_path: str | None = None

        with self._connect() as conn:
            conn.execute("BEGIN TRANSACTION")
            try:
                if rows:
                    tx_ids = list({r.source_transaction_id for r in rows})
                    id_df = pd.DataFrame({"source_transaction_id": tx_ids})
                    conn.register("incoming_ids", id_df)

                    count_res = conn.execute(
                        """
                        SELECT COUNT(*)
                        FROM transactions t
                        INNER JOIN incoming_ids i
                            ON t.source_transaction_id = i.source_transaction_id
                        WHERE t.source_id = ? AND t.is_current = TRUE
                        """,
                        [run.source_id],
                    ).fetchone()
                    superseded_count = int(count_res[0]) if count_res is not None else 0

                    if superseded_count > 0:
                        conn.execute(
                            """
                            UPDATE transactions
                            SET is_current = FALSE, superseded_by_run_id = ?
                            WHERE source_id = ?
                              AND is_current = TRUE
                              AND source_transaction_id IN (
                                  SELECT source_transaction_id FROM incoming_ids
                              )
                            """,
                            [run.run_id, run.source_id],
                        )

                    records_df = pd.DataFrame([r.model_dump() for r in rows])
                    conn.register("incoming_rows", records_df)
                    conn.execute("INSERT INTO transactions SELECT * FROM incoming_rows")

                    run_parquet_dir = self.parquet_dir / run.source_id
                    run_parquet_dir.mkdir(parents=True, exist_ok=True)
                    out_file = run_parquet_dir / f"{run.run_id}.parquet"
                    table = pa.Table.from_pandas(records_df, preserve_index=False)
                    pq.write_table(table, out_file)
                    parquet_path = str(out_file)

                conn.execute(
                    """
                    INSERT INTO import_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                        superseded_count,
                        run.schema_version,
                        run.status,
                        run.notes,
                    ],
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return superseded_count, parquet_path

    def get_status(self) -> dict[str, Any]:
        """Return warehouse summary counts."""
        with self._connect() as conn:
            runs_count = conn.execute("SELECT COUNT(*) FROM import_runs").fetchone()
            tx_counts = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_rows,
                    COALESCE(SUM(CASE WHEN is_current THEN 1 ELSE 0 END), 0) AS current_rows,
                    COALESCE(SUM(CASE WHEN NOT is_current THEN 1 ELSE 0 END), 0) AS superseded_rows,
                    COALESCE(SUM(CASE WHEN is_synthetic THEN 1 ELSE 0 END), 0) AS synthetic_rows
                FROM transactions
                """
            ).fetchone()

        return {
            "import_runs": int(runs_count[0]) if runs_count else 0,
            "total_rows": int(tx_counts[0]) if tx_counts else 0,
            "current_rows": int(tx_counts[1]) if tx_counts else 0,
            "superseded_rows": int(tx_counts[2]) if tx_counts else 0,
            "synthetic_rows": int(tx_counts[3]) if tx_counts else 0,
        }
