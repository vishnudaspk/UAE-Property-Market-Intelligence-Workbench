"""Tests for vectorised DLD CSV ingestion, two-level model, and metric rules."""

import json
from pathlib import Path

import duckdb
import pytest

from royal_haven_intel.config import load_dld_column_map
from royal_haven_intel.ingest.dld_csv import import_dld_csv, inspect_csv
from royal_haven_intel.source_registry import SourceRegistry
from royal_haven_intel.storage import WarehouseStorage


def test_inspect_and_import_synthetic_22col_fixture(tmp_path: Path) -> None:
    registry = SourceRegistry.from_yaml(Path("config/sources.yaml"))
    column_map = load_dld_column_map(Path("config/dld_column_map.yaml"))
    fixture_path = Path("tests/fixtures/synthetic_dld_transactions.csv")

    inspection = inspect_csv(fixture_path, column_map)
    assert inspection.row_count == 11
    assert len(inspection.detected_headers) == 22
    assert inspection.unmapped_headers == []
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
    assert summary.run.row_count_raw == 11
    # 10 accepted (1 rejected: negative TRANS_VALUE on SYN-2026-0006)
    assert summary.run.row_count_accepted == 10
    assert summary.run.row_count_rejected == 1
    assert summary.extreme_area_ratio_count == 1
    assert summary.event_inconsistent_count == 2
    assert summary.parquet_path is not None
    assert Path(summary.parquet_path).exists()

    with duckdb.connect(str(tmp_path / "warehouse" / "test.duckdb")) as conn:
        # Identical rows inside one file get occurrence_index 1, 2
        occ = conn.execute(
            "SELECT occurrence_index FROM transaction_properties "
            "WHERE source_transaction_id = 'SYN-MULTI-REP' ORDER BY occurrence_index"
        ).fetchall()
        assert occ == [(1,), (2,)]

        # Multi-property events have event_value_aed = NULL
        multi_ev = conn.execute(
            "SELECT source_transaction_id, property_record_count, multi_property_event, "
            "event_value_aed, event_value_status "
            "FROM transaction_events WHERE multi_property_event = TRUE "
            "ORDER BY source_transaction_id"
        ).fetchall()
        assert multi_ev == [
            ("SYN-MULTI-REP", 2, True, None, "unknown_multi_property"),
            ("SYN-MULTI-VAR", 2, True, None, "unknown_multi_property"),
        ]

        # event_inconsistent flagged for SYN-2026-0001 (Sales vs Mortgage)
        inc_tx = conn.execute(
            "SELECT DISTINCT source_transaction_id FROM review_event_inconsistent"
        ).fetchall()
        assert inc_tx == [("SYN-2026-0001",)]

    # Separate sale_events vs sale_property_records
    vol = storage.get_sales_volume_metrics(include_synthetic=True)
    assert vol["sale_events"] == 7
    assert vol["sale_property_records"] == 9

    # Unit AED/sqft excludes Mortgage, Land, multi-property events, differing & missing areas
    unit_metrics = storage.query_sale_price_per_sqft(property_type="Unit", include_synthetic=True)
    tx_ids = {r["event_key"].split("|")[0] for r in unit_metrics}
    assert tx_ids == {"SYN-2026-0001", "SYN-2026-0002"}
    with pytest.raises(ValueError):
        storage.query_sale_price_per_sqft(property_type="", include_synthetic=True)


def test_pii_and_extra_columns_handled_safely(tmp_path: Path) -> None:
    registry = SourceRegistry.from_yaml(Path("config/sources.yaml"))
    column_map = load_dld_column_map(Path("config/dld_column_map.yaml"))

    csv_path = tmp_path / "extra_and_pii.csv"
    csv_path.write_text(
        "TRANSACTION_NUMBER,INSTANCE_DATE,GROUP_EN,AREA_EN,PROP_TYPE_EN,"
        "TRANS_VALUE,PROCEDURE_AREA,ACTUAL_AREA,EXTRA_NOTE,buyer_phone\n"
        "SYN-EXTRA-1,2026-12-07 09:00:00,Sales,Business Bay,Unit,"
        "2000000,100.0,100.0,Keep this note,+971500000000\n",
        encoding="utf-8",
    )

    storage = WarehouseStorage(
        db_path=tmp_path / "warehouse" / "test.duckdb",
        parquet_dir=tmp_path / "warehouse" / "parquet",
    )
    summary = import_dld_csv(
        csv_path=csv_path,
        source_id="synthetic_test_fixture",
        registry=registry,
        column_map=column_map,
        storage=storage,
        raw_dir=tmp_path / "raw",
        is_synthetic=True,
    )

    assert summary.quarantined_pii_headers == ["buyer_phone"]
    assert summary.unmapped_headers == ["EXTRA_NOTE"]

    with duckdb.connect(str(tmp_path / "warehouse" / "test.duckdb")) as conn:
        cols = [c[0] for c in conn.execute("DESCRIBE transaction_properties").fetchall()]
        assert "buyer_phone" not in cols
        extra_row = conn.execute("SELECT raw_extra FROM transaction_properties").fetchone()
    assert extra_row is not None
    assert json.loads(extra_row[0]) == {"EXTRA_NOTE": "Keep this note"}
