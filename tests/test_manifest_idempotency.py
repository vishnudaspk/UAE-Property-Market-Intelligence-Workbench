"""Tests for idempotency, overlapping imports, possible_revisions, coverage_diff, and rebuild."""

from pathlib import Path

import duckdb

from royal_haven_intel.cli import rebuild_warehouse_from_raw
from royal_haven_intel.config import load_dld_column_map
from royal_haven_intel.ingest.dld_csv import import_dld_csv
from royal_haven_intel.source_registry import SourceRegistry
from royal_haven_intel.storage import WarehouseStorage, compute_sha256


def test_identical_reimport_is_noop_and_rebuild_reproduces_counts(tmp_path: Path) -> None:
    registry = SourceRegistry.from_yaml(Path("config/sources.yaml"))
    column_map = load_dld_column_map(Path("config/dld_column_map.yaml"))
    fixture_path = Path("tests/fixtures/synthetic_dld_transactions.csv")
    original_hash = compute_sha256(fixture_path)

    db_path = tmp_path / "warehouse" / "test.duckdb"
    parquet_dir = tmp_path / "warehouse" / "parquet"
    raw_dir = tmp_path / "raw"
    storage = WarehouseStorage(db_path=db_path, parquet_dir=parquet_dir)

    first = import_dld_csv(
        csv_path=fixture_path,
        source_id="synthetic_test_fixture",
        registry=registry,
        column_map=column_map,
        storage=storage,
        raw_dir=raw_dir,
        is_synthetic=True,
    )
    second = import_dld_csv(
        csv_path=fixture_path,
        source_id="synthetic_test_fixture",
        registry=registry,
        column_map=column_map,
        storage=storage,
        raw_dir=raw_dir,
        is_synthetic=True,
    )

    assert first.run.status == "completed"
    assert second.run.status == "skipped_duplicate"
    assert compute_sha256(Path(first.run.raw_archive_path)) == original_hash

    before_status = storage.get_status()
    rebuilt = rebuild_warehouse_from_raw(
        raw_dir=raw_dir,
        db_path=db_path,
        parquet_dir=parquet_dir,
        registry=registry,
        column_map=column_map,
        include_synthetic=True,
    )
    assert rebuilt["replayed_files"] == 1
    assert rebuilt["transaction_properties"] == before_status["transaction_properties"]
    assert rebuilt["transaction_events"] == before_status["transaction_events"]
    assert rebuilt["review_extreme_area_ratios"] == before_status["review_extreme_area_ratios"]


def test_overlapping_import_flags_possible_revision_and_coverage_diff(tmp_path: Path) -> None:
    registry = SourceRegistry.from_yaml(Path("config/sources.yaml"))
    column_map = load_dld_column_map(Path("config/dld_column_map.yaml"))
    storage = WarehouseStorage(
        db_path=tmp_path / "warehouse" / "test.duckdb",
        parquet_dir=tmp_path / "warehouse" / "parquet",
    )

    file_v1 = tmp_path / "export_v1.csv"
    file_v1.write_text(
        "TRANSACTION_NUMBER,INSTANCE_DATE,GROUP_EN,PROCEDURE_EN,AREA_EN,PROP_TYPE_EN,"
        "ROOMS_EN,PROJECT_EN,TRANS_VALUE,PROCEDURE_AREA,ACTUAL_AREA\n"
        "SYN-100,2026-12-07 10:00:00,Sales,Sale,Business Bay,Unit,1 B/R,Proj A,"
        "2000000,100.0,100.0\n"
        "SYN-101,2026-12-07 11:00:00,Sales,Sale,Dubai Marina,Unit,2 B/R,Proj B,"
        "3000000,150.0,150.0\n",
        encoding="utf-8",
    )
    import_dld_csv(
        csv_path=file_v1,
        source_id="synthetic_test_fixture",
        registry=registry,
        column_map=column_map,
        storage=storage,
        raw_dir=tmp_path / "raw",
        is_synthetic=True,
    )

    # Overlapping file:
    # - SYN-100 has a changed TRANS_VALUE -> flagged in review_possible_revisions, NOT overwritten
    # - SYN-101 is omitted from file_v2 -> flagged in review_coverage_diff (absent_from_new_file)
    # - SYN-102 is new -> inserted & flagged in review_coverage_diff (new_in_overlapping_range)
    file_v2 = tmp_path / "export_v2.csv"
    file_v2.write_text(
        "TRANSACTION_NUMBER,INSTANCE_DATE,GROUP_EN,PROCEDURE_EN,AREA_EN,PROP_TYPE_EN,"
        "ROOMS_EN,PROJECT_EN,TRANS_VALUE,PROCEDURE_AREA,ACTUAL_AREA\n"
        "SYN-100,2026-12-07 10:00:00,Sales,Sale,Business Bay,Unit,1 B/R,Proj A,"
        "2100000,100.0,100.0\n"
        "SYN-102,2026-12-07 12:00:00,Sales,Sale,JVC,Unit,1 B/R,Proj C,"
        "1200000,70.0,70.0\n",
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

    assert run2.run.new_property_records == 2
    assert run2.run.possible_revisions_count == 1
    assert run2.run.coverage_diff_absent_count == 2
    assert run2.run.coverage_diff_new_count == 2

    with duckdb.connect(str(tmp_path / "warehouse" / "test.duckdb")) as conn:
        vals_100 = conn.execute(
            "SELECT transaction_value_aed FROM transaction_properties "
            "WHERE source_transaction_id = 'SYN-100' ORDER BY transaction_value_aed"
        ).fetchall()
        revs = conn.execute("SELECT COUNT(*) FROM review_possible_revisions").fetchone()

    # Both rows preserved; nothing auto-superseded
    assert vals_100 == [(2000000.0,), (2100000.0,)]
    assert revs == (1,)
