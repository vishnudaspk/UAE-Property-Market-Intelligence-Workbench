"""Tests for DLD CSV inspection, YAML mapping, validation, and PII quarantine."""

from pathlib import Path

import duckdb

from royal_haven_intel.config import load_dld_column_map
from royal_haven_intel.ingest.dld_csv import import_dld_csv, inspect_csv
from royal_haven_intel.source_registry import SourceRegistry
from royal_haven_intel.storage import WarehouseStorage


def test_inspect_and_import_synthetic_fixture(tmp_path: Path) -> None:
    registry = SourceRegistry.from_yaml(Path("config/sources.yaml"))
    column_map = load_dld_column_map(Path("config/dld_column_map.yaml"))
    fixture_path = Path("tests/fixtures/synthetic_dld_transactions.csv")

    inspection = inspect_csv(fixture_path, column_map)
    assert inspection.row_count == 6
    assert "Transaction Number" in inspection.detected_headers
    assert inspection.quarantined_pii_headers == []

    storage = WarehouseStorage(
        db_path=tmp_path / "warehouse" / "test.duckdb",
        parquet_dir=tmp_path / "warehouse" / "parquet",
    )
    summary = import_dld_csv(
        csv_path=fixture_path,
        source_id="synthetic_test_fixture",
        registry=registry,
        column_map=column_map,
        storage=storage,
        raw_dir=tmp_path / "raw",
        is_synthetic=True,
    )

    assert summary.run.status == "completed"
    assert summary.run.row_count_raw == 6
    assert summary.run.row_count_accepted == 4
    assert summary.run.row_count_rejected == 2
    assert summary.parquet_path is not None
    assert Path(summary.parquet_path).exists()

    with duckdb.connect(str(tmp_path / "warehouse" / "test.duckdb")) as conn:
        rows = conn.execute(
            "SELECT transaction_class, is_synthetic FROM transactions"
        ).fetchall()
    assert len(rows) == 4
    assert all(r[0] == "unknown" and r[1] is True for r in rows)


def test_pii_columns_are_quarantined(tmp_path: Path) -> None:
    registry = SourceRegistry.from_yaml(Path("config/sources.yaml"))
    column_map = load_dld_column_map(Path("config/dld_column_map.yaml"))

    csv_with_pii = tmp_path / "with_pii.csv"
    csv_with_pii.write_text(
        "Transaction Number,Transaction Date,Transaction Type,Area,Property Type,"
        "Amount,Transaction Size (sq.m),buyer_phone,owner_email\n"
        "SYN-PII-1,2026-01-10,Sales,Business Bay,Unit,2000000,100.0,+971500000000,a@b.com\n",
        encoding="utf-8",
    )

    storage = WarehouseStorage(
        db_path=tmp_path / "warehouse" / "test.duckdb",
        parquet_dir=tmp_path / "warehouse" / "parquet",
    )
    summary = import_dld_csv(
        csv_path=csv_with_pii,
        source_id="synthetic_test_fixture",
        registry=registry,
        column_map=column_map,
        storage=storage,
        raw_dir=tmp_path / "raw",
        is_synthetic=True,
    )

    assert summary.quarantined_pii_headers == ["buyer_phone", "owner_email"]
    assert summary.run.row_count_accepted == 1

    with duckdb.connect(str(tmp_path / "warehouse" / "test.duckdb")) as conn:
        cols = [c[0] for c in conn.execute("DESCRIBE transactions").fetchall()]
    assert "buyer_phone" not in cols
    assert "owner_email" not in cols
