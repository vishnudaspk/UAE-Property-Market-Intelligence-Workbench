"""Tests for the read-only overlap-check CLI."""

from pathlib import Path

import duckdb
from typer.testing import CliRunner

from royal_haven_intel import cli
from royal_haven_intel.config import Settings, load_dld_column_map
from royal_haven_intel.ingest.dld_csv import import_dld_csv
from royal_haven_intel.source_registry import SourceRegistry
from royal_haven_intel.storage import WarehouseStorage, compute_sha256


def test_overlap_check_reports_without_mutating_warehouse_or_sources(
    tmp_path: Path,
    monkeypatch,
) -> None:
    repository = Path(__file__).resolve().parents[1]
    registry = SourceRegistry.from_yaml(repository / "config" / "sources.yaml")
    column_map = load_dld_column_map(repository / "config" / "dld_column_map.yaml")
    database = tmp_path / "warehouse" / "test.duckdb"
    parquet_dir = tmp_path / "warehouse" / "parquet"
    raw_dir = tmp_path / "raw"
    storage = WarehouseStorage(db_path=database, parquet_dir=parquet_dir)
    header = (
        "TRANSACTION_NUMBER,INSTANCE_DATE,GROUP_EN,PROCEDURE_EN,AREA_EN,"
        "PROP_TYPE_EN,TRANS_VALUE,PROCEDURE_AREA,ACTUAL_AREA\n"
    )
    source_rows = (
        "SYN-OVERLAP-A,2026-12-07 10:00:00,Sales,Sale,JVC,Unit,1000000,50,50\n"
        "SYN-OVERLAP-B,2026-12-07 11:00:00,Sales,Sale,JVC,Unit,2000000,60,60\n"
    )
    original_csv = tmp_path / "original.csv"
    original_csv.write_text(header + source_rows, encoding="utf-8")
    import_dld_csv(
        csv_path=original_csv,
        source_id="synthetic_test_fixture",
        registry=registry,
        column_map=column_map,
        storage=storage,
        raw_dir=raw_dir,
        is_synthetic=True,
    )

    incoming_csv = tmp_path / "incoming.csv"
    incoming_csv.write_text(
        header
        + "SYN-OVERLAP-A,2026-12-07 10:00:00,Sales,Sale,JVC,Unit,1000000,50,50\n"
        + "SYN-OVERLAP-B,2026-12-07 11:00:00,Sales,Sale,JVC,Unit,2100000,60,60\n"
        + "SYN-OVERLAP-C,2026-12-07 12:00:00,Sales,Sale,JVC,Unit,3000000,70,70\n",
        encoding="utf-8",
    )
    settings = Settings(
        project_root=repository,
        data_dir=tmp_path / "local-data",
        config_dir=repository / "config",
        warehouse_path=database,
    )
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    database_hash_before = compute_sha256(database)
    source_hash_before = compute_sha256(incoming_csv)
    raw_hashes_before = {
        file.relative_to(raw_dir): compute_sha256(file)
        for file in raw_dir.rglob("*")
        if file.is_file()
    }
    with duckdb.connect(str(database), read_only=True) as conn:
        import_runs_before = conn.execute("SELECT COUNT(*) FROM import_runs").fetchone()
        properties_before = conn.execute(
            "SELECT COUNT(*) FROM transaction_properties"
        ).fetchone()

    result = CliRunner().invoke(
        cli.app,
        [
            "overlap-check",
            str(incoming_csv),
            "--source-id",
            "synthetic_test_fixture",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "Rows already present: 1" in result.output
    assert "New rows: 2" in result.output
    assert "Possible revisions (flagged, not applied): 1" in result.output
    assert "Coverage diff (absent_from_new_file/new_in_overlapping_range): 1/2" in result.output
    assert "Read-only:" in result.output
    assert compute_sha256(database) == database_hash_before
    assert compute_sha256(incoming_csv) == source_hash_before
    assert {
        file.relative_to(raw_dir): compute_sha256(file)
        for file in raw_dir.rglob("*")
        if file.is_file()
    } == raw_hashes_before
    with duckdb.connect(str(database), read_only=True) as conn:
        assert conn.execute("SELECT COUNT(*) FROM import_runs").fetchone() == import_runs_before
        assert (
            conn.execute("SELECT COUNT(*) FROM transaction_properties").fetchone()
            == properties_before
        )
