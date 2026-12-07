"""Tests for vectorised DLD CSV ingestion, two-level model, and metric rules."""

import json
from pathlib import Path

import duckdb
import pandas as pd
import pytest

from royal_haven_intel.config import load_dld_column_map
from royal_haven_intel.ingest.dld_csv import (
    _compute_fingerprints_vectorised,
    import_dld_csv,
    inspect_csv,
)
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
    assert summary.event_inconsistent_count == 0
    assert summary.linked_cross_group_events_count == 1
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

        # Cross-group Sales/Mortgage records are linked informationally, not errors.
        linked = conn.execute(
            "SELECT source_transaction_id, sales_event_key, mortgage_event_key "
            "FROM review_linked_cross_group_events"
        ).fetchall()
        assert linked == [
            (
                "SYN-2026-0001",
                "SYN-2026-0001|Sales|Lease to Own Registration",
                "SYN-2026-0001|Mortgage|Lease to Own Registration",
            )
        ]
        assert conn.execute("SELECT COUNT(*) FROM review_event_inconsistent").fetchone() == (0,)

        # The same transaction number in Sales and Mortgage remains two events.
        cross_group_events = conn.execute(
            "SELECT COUNT(*) FROM transaction_events "
            "WHERE source_transaction_id = 'SYN-2026-0001'"
        ).fetchone()
        assert cross_group_events == (2,)

        repeated_values = conn.execute(
            "SELECT transaction_value_aed FROM transaction_properties "
            "WHERE source_transaction_id = 'SYN-MULTI-REP' "
            "ORDER BY occurrence_index"
        ).fetchall()
        differing_values = conn.execute(
            "SELECT transaction_value_aed FROM transaction_properties "
            "WHERE source_transaction_id = 'SYN-MULTI-VAR' "
            "ORDER BY transaction_value_aed"
        ).fetchall()
        assert repeated_values == [(3_000_000.0,), (3_000_000.0,)]
        assert differing_values == [(1_500_000.0,), (1_800_000.0,)]

        provenance = conn.execute(
            "SELECT source_file_name, source_file_hash, source_row_number "
            "FROM transaction_properties WHERE source_transaction_id = 'SYN-2026-0002'"
        ).fetchone()
        assert provenance is not None
        assert provenance[0] == fixture_path.name
        assert len(provenance[1]) == 64
        assert provenance[2] == 3

    # Separate sale_events vs sale_property_records
    vol = storage.get_sales_volume_metrics(include_synthetic=True)
    assert vol["sale_events"] == 7
    assert vol["sale_property_records"] == 9

    # Procedure classifications are unapproved, so otherwise-eligible prices stay blocked.
    with pytest.raises(ValueError, match="procedure mapping"):
        storage.query_sale_price_per_sqft(property_type="Unit", include_synthetic=True)
    with duckdb.connect(str(tmp_path / "warehouse" / "test.duckdb")) as conn:
        gated_reason = conn.execute(
            "SELECT price_per_sqft, price_per_sqft_reason FROM transaction_properties "
            "WHERE source_transaction_id = 'SYN-2026-0002'"
        ).fetchone()
        singleton_event = conn.execute(
            "SELECT event_value_aed, event_value_status FROM transaction_events "
            "WHERE source_transaction_id = 'SYN-2026-0002'"
        ).fetchone()
    assert gated_reason == (None, "procedure_mapping_unapproved")
    assert singleton_event == (None, "procedure_mapping_unapproved")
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
        "2000000,100.0,100.0,Keep this note,SYNTHETIC_PHONE\n",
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


def test_fingerprint_uses_all_22_mapped_fields_deterministically() -> None:
    column_map = load_dld_column_map(Path("config/dld_column_map.yaml"))
    fixture_path = Path("tests/fixtures/synthetic_dld_transactions.csv")
    source = pd.read_csv(fixture_path, dtype=str, keep_default_na=False)
    canonical_columns = [
        column_map.columns[canonical][0] for canonical in column_map.columns
    ]

    assert len(canonical_columns) == 22
    fingerprint = _compute_fingerprints_vectorised(source.iloc[[0]], canonical_columns)[0]
    reordered = source.loc[:, list(reversed(source.columns))]
    reordered_fingerprint = _compute_fingerprints_vectorised(
        reordered.iloc[[0]], canonical_columns
    )[0]
    assert reordered_fingerprint == fingerprint

    for column in canonical_columns:
        changed = source.iloc[[0]].copy()
        changed.loc[changed.index[0], column] += "_changed"
        assert _compute_fingerprints_vectorised(changed, canonical_columns)[0] != fingerprint


def test_event_reviews_separate_cross_group_links_and_inconsistencies(tmp_path: Path) -> None:
    registry = SourceRegistry.from_yaml(Path("config/sources.yaml"))
    column_map = load_dld_column_map(Path("config/dld_column_map.yaml"))
    headers = [
        "TRANSACTION_NUMBER",
        "INSTANCE_DATE",
        "GROUP_EN",
        "PROCEDURE_EN",
        "AREA_EN",
        "PROP_TYPE_EN",
        "TRANS_VALUE",
        "PROCEDURE_AREA",
        "ACTUAL_AREA",
    ]
    rows = [
        ("SYN-LINK", "2026-12-01 10:00:00", "Sales", "Lease to Own Registration", "100"),
        ("SYN-LINK", "2026-12-01 10:00:00", "Mortgage", "Lease to Own Registration", "100"),
        ("SYN-DATE", "2026-12-02 10:00:00", "Sales", "Sale", "100"),
        ("SYN-DATE", "2026-12-03 10:00:00", "Sales", "Sale", "100"),
        ("SYN-PROC", "2026-12-04 10:00:00", "Sales", "Sale", "100"),
        ("SYN-PROC", "2026-12-04 10:00:00", "Sales", "Delayed Sell", "100"),
    ]
    csv_path = tmp_path / "event_classification.csv"
    csv_path.write_text(
        ",".join(headers)
        + "\n"
        + "\n".join(
            ",".join(
                [
                    tx_id,
                    instance_date,
                    group,
                    procedure,
                    "Business Bay",
                    "Unit",
                    "2000000",
                    area,
                    area,
                ]
            )
            for tx_id, instance_date, group, procedure, area in rows
        )
        + "\n",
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

    assert summary.event_inconsistent_count == 4
    assert summary.linked_cross_group_events_count == 1
    with duckdb.connect(str(tmp_path / "warehouse" / "test.duckdb")) as conn:
        event_rows = conn.execute(
            "SELECT property_record_count FROM transaction_events "
            "WHERE source_transaction_id = 'SYN-DATE'"
        ).fetchone()
        classifications = conn.execute(
            "SELECT inconsistency_type, COUNT(*) FROM review_event_inconsistent "
            "GROUP BY inconsistency_type ORDER BY inconsistency_type"
        ).fetchall()
        linked_rows = conn.execute(
            "SELECT COUNT(*) FROM review_linked_cross_group_events"
        ).fetchone()
    assert event_rows == (2,)
    assert classifications == [
        ("date_disagreement_within_event", 2),
        ("procedure_disagreement_at_candidate_event_level", 2),
    ]
    assert linked_rows == (1,)
