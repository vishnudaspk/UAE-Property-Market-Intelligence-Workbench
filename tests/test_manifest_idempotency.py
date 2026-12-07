"""Tests for immutable raw archival, SHA-256 idempotency, and row superseding."""

from pathlib import Path

import duckdb

from royal_haven_intel.config import load_dld_column_map
from royal_haven_intel.ingest.dld_csv import import_dld_csv
from royal_haven_intel.source_registry import SourceRegistry
from royal_haven_intel.storage import WarehouseStorage, compute_sha256


def test_identical_reimport_is_idempotent_and_raw_unchanged(tmp_path: Path) -> None:
    registry = SourceRegistry.from_yaml(Path("config/sources.yaml"))
    column_map = load_dld_column_map(Path("config/dld_column_map.yaml"))
    fixture_path = Path("tests/fixtures/synthetic_dld_transactions.csv")
    original_hash = compute_sha256(fixture_path)

    storage = WarehouseStorage(
        db_path=tmp_path / "warehouse" / "test.duckdb",
        parquet_dir=tmp_path / "warehouse" / "parquet",
    )
    first = import_dld_csv(
        csv_path=fixture_path,
        source_id="synthetic_test_fixture",
        registry=registry,
        column_map=column_map,
        storage=storage,
        raw_dir=tmp_path / "raw",
        is_synthetic=True,
    )
    second = import_dld_csv(
        csv_path=fixture_path,
        source_id="synthetic_test_fixture",
        registry=registry,
        column_map=column_map,
        storage=storage,
        raw_dir=tmp_path / "raw",
        is_synthetic=True,
    )

    assert first.run.status == "completed"
    assert second.run.status == "skipped_duplicate"
    assert second.run.row_count_accepted == 0
    assert compute_sha256(Path(first.run.raw_archive_path)) == original_hash

    stats = storage.get_status()
    assert stats["total_rows"] == 4
    assert stats["current_rows"] == 4


def test_overlapping_corrected_file_supersedes_without_losing_history(tmp_path: Path) -> None:
    registry = SourceRegistry.from_yaml(Path("config/sources.yaml"))
    column_map = load_dld_column_map(Path("config/dld_column_map.yaml"))
    storage = WarehouseStorage(
        db_path=tmp_path / "warehouse" / "test.duckdb",
        parquet_dir=tmp_path / "warehouse" / "parquet",
    )

    file_v1 = tmp_path / "export_v1.csv"
    file_v1.write_text(
        "Transaction Number,Transaction Date,Transaction Type,Area,Property Type,"
        "Amount,Transaction Size (sq.m)\n"
        "SYN-100,2026-01-10,Sales,Business Bay,Unit,2000000,100.0\n"
        "SYN-101,2026-01-11,Sales,Dubai Marina,Unit,3000000,150.0\n",
        encoding="utf-8",
    )
    run1 = import_dld_csv(
        csv_path=file_v1,
        source_id="synthetic_test_fixture",
        registry=registry,
        column_map=column_map,
        storage=storage,
        raw_dir=tmp_path / "raw",
        is_synthetic=True,
    )
    assert run1.run.row_count_accepted == 2

    # Overlapping export: SYN-100 corrected to 2,100,000 AED, plus new SYN-102
    file_v2 = tmp_path / "export_v2.csv"
    file_v2.write_text(
        "Transaction Number,Transaction Date,Transaction Type,Area,Property Type,"
        "Amount,Transaction Size (sq.m)\n"
        "SYN-100,2026-01-10,Sales,Business Bay,Unit,2100000,100.0\n"
        "SYN-102,2026-01-12,Sales,JVC,Unit,1200000,70.0\n",
        encoding="utf-8",
    )
    run2 = import_dld_csv(
        csv_path=file_v2,
        source_id="synthetic_test_fixture",
        registry=registry,
        column_map=column_map,
        storage=storage,
        raw_dir=tmp_path / "raw",
        is_synthetic=True,
    )
    assert run2.run.row_count_accepted == 2
    assert run2.run.superseded_rows == 1

    with duckdb.connect(str(tmp_path / "warehouse" / "test.duckdb")) as conn:
        current_100 = conn.execute(
            "SELECT amount_aed, is_current FROM transactions "
            "WHERE source_transaction_id = 'SYN-100' ORDER BY extracted_at_utc"
        ).fetchall()
        total_current = conn.execute(
            "SELECT COUNT(*) FROM transactions WHERE is_current = TRUE"
        ).fetchone()

    assert current_100 == [(2000000.0, False), (2100000.0, True)]
    assert total_current == (3,)
