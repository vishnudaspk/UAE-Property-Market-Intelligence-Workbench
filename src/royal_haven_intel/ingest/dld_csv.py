"""Vectorised manual DLD Transactions CSV inspector and importer (Milestone 1.2)."""

from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4

import numpy as np
import pandas as pd

from royal_haven_intel.config import DLDColumnMapConfig
from royal_haven_intel.models import (
    CSVInspectionResult,
    ImportRun,
    ImportSummary,
    RejectedRow,
)
from royal_haven_intel.source_registry import SourceRegistry
from royal_haven_intel.storage import WarehouseStorage, archive_raw_file, compute_sha256
from royal_haven_intel.transform.units import evaluate_area_and_price_vectorised

logger = logging.getLogger(__name__)

REQUIRED_CANONICAL_FIELDS = (
    "source_transaction_id",
    "transaction_datetime",
    "transaction_type_raw",
    "area_name",
    "property_type_raw",
    "transaction_value_aed",
)


def _find_pii_headers(headers: list[str], patterns: list[str]) -> list[str]:
    """Identify any CSV headers matching configured PII substrings."""
    lowered_patterns = [p.lower() for p in patterns]
    return [
        header
        for header in headers
        if any(pat in header.strip().lower() for pat in lowered_patterns)
    ]


def _resolve_column_mapping(
    headers: list[str],
    column_map: DLDColumnMapConfig,
) -> tuple[dict[str, str], list[str]]:
    """Map canonical field names to actual CSV headers."""
    header_lookup = {h.strip(): h for h in headers}
    mapped: dict[str, str] = {}
    used_headers: set[str] = set()

    for canonical, candidates in column_map.columns.items():
        for candidate in candidates:
            if candidate in header_lookup:
                actual = header_lookup[candidate]
                mapped[canonical] = actual
                used_headers.add(actual)
                break

    unmapped = [h for h in headers if h not in used_headers]
    return mapped, unmapped


def inspect_csv(csv_path: Path, column_map: DLDColumnMapConfig) -> CSVInspectionResult:
    """Inspect a CSV file's headers, row count, mapping coverage, and PII columns."""
    if not csv_path.exists():
        raise FileNotFoundError(f"CSV file not found: {csv_path}")

    df = pd.read_csv(
        csv_path,
        encoding=column_map.encoding,
        sep=column_map.delimiter,
        dtype=str,
        keep_default_na=False,
    )
    headers = [str(c) for c in df.columns.tolist()]
    pii_headers = _find_pii_headers(headers, column_map.pii_column_patterns)
    safe_headers = [h for h in headers if h not in set(pii_headers)]
    mapped, unmapped = _resolve_column_mapping(safe_headers, column_map)

    return CSVInspectionResult(
        file_path=str(csv_path),
        encoding=column_map.encoding,
        row_count=len(df),
        detected_headers=headers,
        mapped_columns=mapped,
        unmapped_headers=unmapped,
        quarantined_pii_headers=pii_headers,
    )


def _parse_datetime_series(series: pd.Series, formats: list[str]) -> pd.Series:
    """Parse a string Series into datetimes vectorised across configured formats."""
    parsed = pd.Series(pd.NaT, index=series.index, dtype="datetime64[ns]")
    remaining = series.str.strip() != ""
    for fmt in formats:
        if not remaining.any():
            break
        attempt = pd.to_datetime(series[remaining], format=fmt, errors="coerce")
        hit = attempt.notna()
        if hit.any():
            parsed.loc[attempt.index[hit]] = attempt[hit]
            remaining.loc[attempt.index[hit]] = False
    if remaining.any():
        fallback = pd.to_datetime(series[remaining], format="ISO8601", errors="coerce")
        hit = fallback.notna()
        if hit.any():
            parsed.loc[fallback.index[hit]] = fallback[hit]
    return parsed


def _compute_fingerprints_vectorised(df: pd.DataFrame, cols: list[str]) -> list[str]:
    """Hash trimmed source-field values in canonical field order."""
    columns_lists = [df[c].tolist() for c in cols]
    sha256 = hashlib.sha256
    return [
        sha256(
            json.dumps(row_vals, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        for row_vals in zip(*columns_lists, strict=True)
    ]


def _opt_col(df: pd.DataFrame, mapped: dict[str, str], canonical: str) -> pd.Series:
    """Return stripped column as object Series with NaN/None for empty strings."""
    col = mapped.get(canonical)
    if col is None:
        return pd.Series([None] * len(df), index=df.index, dtype="object")
    s: pd.Series = df[col]
    return s.where(s != "")


def _opt_num_col(df: pd.DataFrame, mapped: dict[str, str], canonical: str) -> pd.Series:
    """Return numeric Series with NaN for empty, invalid, or non-positive values."""
    col = mapped.get(canonical)
    if col is None:
        return pd.Series(np.nan, index=df.index, dtype="float64")
    cleaned = df[col].str.replace(",", "", regex=False)
    nums = pd.to_numeric(cleaned, errors="coerce")
    return nums.where(nums > 0, np.nan)


def prepare_overlap_check_rows(
    csv_path: Path,
    column_map: DLDColumnMapConfig,
) -> tuple[pd.DataFrame, date | None, date | None]:
    """Prepare accepted row identities for a read-only overlap preview."""
    if not csv_path.exists():
        raise FileNotFoundError(f"CSV file not found: {csv_path}")

    df = pd.read_csv(
        csv_path,
        encoding=column_map.encoding,
        sep=column_map.delimiter,
        dtype=str,
        keep_default_na=False,
    )
    headers = [str(c) for c in df.columns.tolist()]
    pii_headers = _find_pii_headers(headers, column_map.pii_column_patterns)
    safe_headers = [header for header in headers if header not in set(pii_headers)]
    mapped, _ = _resolve_column_mapping(safe_headers, column_map)
    missing_required = [field for field in REQUIRED_CANONICAL_FIELDS if field not in mapped]
    if missing_required:
        raise ValueError(
            f"Missing required mapped columns in {csv_path.name}: {missing_required}. "
            f"Detected headers: {headers}"
        )

    df = df.drop(columns=pii_headers, errors="ignore")
    for column in safe_headers:
        df[column] = df[column].str.strip()

    datetime_values = _parse_datetime_series(
        df[mapped["transaction_datetime"]],
        column_map.datetime_formats,
    )
    value_raw = df[mapped["transaction_value_aed"]].str.replace(",", "", regex=False)
    value_aed = pd.to_numeric(value_raw, errors="coerce")
    valid_mask = (
        df[mapped["source_transaction_id"]].ne("")
        & datetime_values.notna()
        & df[mapped["transaction_type_raw"]].ne("")
        & df[mapped["area_name"]].ne("")
        & df[mapped["property_type_raw"]].ne("")
        & value_aed.gt(0)
    )
    valid_df = df.loc[valid_mask].copy()
    valid_datetime = datetime_values.loc[valid_mask]
    valid_values = value_aed.loc[valid_mask]
    fingerprint_columns = [
        mapped[canonical] for canonical in column_map.columns if canonical in mapped
    ]
    fingerprints = _compute_fingerprints_vectorised(valid_df, fingerprint_columns)
    valid_df["__row_fingerprint"] = fingerprints
    valid_df["__occurrence_index"] = (
        valid_df.groupby("__row_fingerprint", sort=False).cumcount() + 1
    )

    procedure = _opt_col(valid_df, mapped, "procedure_type_raw").fillna("")
    overlap_rows = pd.DataFrame(
        {
            "row_fingerprint": valid_df["__row_fingerprint"].to_numpy(),
            "occurrence_index": valid_df["__occurrence_index"].to_numpy(dtype=np.int64),
            "transaction_date": valid_datetime.dt.date.to_numpy(),
            "source_transaction_id": valid_df[mapped["source_transaction_id"]].to_numpy(),
            "transaction_type_raw": valid_df[mapped["transaction_type_raw"]].to_numpy(),
            "procedure_type_raw": procedure.to_numpy(),
            "area_name": valid_df[mapped["area_name"]].to_numpy(),
            "property_type_raw": valid_df[mapped["property_type_raw"]].to_numpy(),
            "project_name": _opt_col(valid_df, mapped, "project_name").fillna("").to_numpy(),
            "rooms_raw": _opt_col(valid_df, mapped, "rooms_raw").fillna("").to_numpy(),
            "transaction_value_aed": valid_values.to_numpy(dtype=np.float64),
            "procedure_area_sqm": _opt_num_col(valid_df, mapped, "procedure_area_sqm").to_numpy(
                dtype=np.float64
            ),
            "actual_area_sqm": _opt_num_col(valid_df, mapped, "actual_area_sqm").to_numpy(
                dtype=np.float64
            ),
        }
    )
    if valid_datetime.empty:
        return overlap_rows, None, None
    return overlap_rows, valid_datetime.dt.date.min(), valid_datetime.dt.date.max()


def import_dld_csv(
    csv_path: Path,
    source_id: str,
    registry: SourceRegistry,
    column_map: DLDColumnMapConfig,
    storage: WarehouseStorage,
    raw_dir: Path,
    is_synthetic: bool = False,
    archive_date_override: datetime | None = None,
    procedure_mapping_approved: bool = False,
) -> ImportSummary:
    """Import a manually downloaded DLD CSV file using vectorised pandas + DuckDB."""
    registry.require_active(source_id)

    if not csv_path.exists():
        raise FileNotFoundError(f"CSV file not found: {csv_path}")

    df = pd.read_csv(
        csv_path,
        encoding=column_map.encoding,
        sep=column_map.delimiter,
        dtype=str,
        keep_default_na=False,
    )
    headers = [str(c) for c in df.columns.tolist()]
    pii_headers = _find_pii_headers(headers, column_map.pii_column_patterns)
    safe_headers = [h for h in headers if h not in set(pii_headers)]
    mapped, unmapped_headers = _resolve_column_mapping(safe_headers, column_map)

    if pii_headers:
        logger.warning("Quarantined PII columns from %s: %s", csv_path.name, pii_headers)
        df = df.drop(columns=pii_headers, errors="ignore")

    missing_required = [f for f in REQUIRED_CANONICAL_FIELDS if f not in mapped]
    if missing_required:
        raise ValueError(
            f"Missing required mapped columns in {csv_path.name}: {missing_required}. "
            f"Detected headers: {headers}"
        )

    file_hash = compute_sha256(csv_path)
    now_utc = archive_date_override or datetime.now(UTC)

    existing_run = storage.has_completed_hash(file_hash=file_hash, source_id=source_id)
    if existing_run is not None:
        skipped_run = ImportRun(
            run_id=str(uuid4()),
            source_id=source_id,
            file_name=csv_path.name,
            file_hash=file_hash,
            raw_archive_path=existing_run.raw_archive_path,
            imported_at_utc=now_utc,
            coverage_start=existing_run.coverage_start,
            coverage_end=existing_run.coverage_end,
            row_count_raw=existing_run.row_count_raw,
            row_count_accepted=0,
            row_count_rejected=0,
            new_property_records=0,
            new_events=0,
            possible_revisions_count=0,
            coverage_diff_absent_count=0,
            coverage_diff_new_count=0,
            schema_version=column_map.schema_version,
            status="skipped_duplicate",
            notes=f"Identical SHA-256 already imported in run {existing_run.run_id}",
        )
        storage.record_skipped_run(skipped_run)
        return ImportSummary(
            run=skipped_run,
            detected_headers=headers,
            unmapped_headers=unmapped_headers,
            quarantined_pii_headers=pii_headers,
            rejection_reasons={},
            rejected_samples=[],
            parquet_path=None,
        )

    archive_path = archive_raw_file(
        source_path=csv_path,
        raw_dir=raw_dir,
        source_id=source_id,
        archive_date=now_utc.date(),
        file_hash=file_hash,
    )

    # Trim whitespace across all non-PII columns (vectorised)
    for col in safe_headers:
        df[col] = df[col].str.strip()

    df["__source_row_number"] = np.arange(1, len(df) + 1, dtype=np.int64)

    # Vectorised validation
    tx_id_s = df[mapped["source_transaction_id"]]
    dt_raw_s = df[mapped["transaction_datetime"]]
    dt_parsed = _parse_datetime_series(dt_raw_s, column_map.datetime_formats)
    tx_type_s = df[mapped["transaction_type_raw"]]
    area_s = df[mapped["area_name"]]
    prop_type_s = df[mapped["property_type_raw"]]
    val_raw_s = df[mapped["transaction_value_aed"]].str.replace(",", "", regex=False)
    val_num = pd.to_numeric(val_raw_s, errors="coerce")

    reason_s = pd.Series("", index=df.index, dtype="object")
    reason_s = reason_s.where(val_num > 0, "non_positive_or_invalid_transaction_value")
    reason_s = reason_s.where(val_raw_s != "", "missing_transaction_value_aed")
    reason_s = reason_s.where(prop_type_s != "", "missing_property_type_raw")
    reason_s = reason_s.where(area_s != "", "missing_area_name")
    reason_s = reason_s.where(tx_type_s != "", "missing_transaction_type_raw")
    reason_s = reason_s.where(dt_parsed.notna(), "invalid_or_missing_transaction_datetime")
    reason_s = reason_s.where(tx_id_s != "", "missing_source_transaction_id")

    rejected_mask = reason_s != ""
    rejected_df = df[rejected_mask]
    rejection_counts = Counter(reason_s[rejected_mask].tolist())
    rejected_samples: list[RejectedRow] = []
    if not rejected_df.empty:
        sample_slice = rejected_df.head(25)
        for idx_val, row_num, tx_v in zip(
            sample_slice.index,
            sample_slice["__source_row_number"].tolist(),
            sample_slice[mapped["source_transaction_id"]].tolist(),
            strict=True,
        ):
            rejected_samples.append(
                RejectedRow(
                    row_number=int(row_num),
                    source_transaction_id=tx_v or None,
                    reason=str(reason_s.loc[idx_val]),
                )
            )

    valid_df = df[~rejected_mask].copy()
    valid_dt = dt_parsed[~rejected_mask]
    valid_val = val_num[~rejected_mask]

    run_id = str(uuid4())
    if valid_df.empty:
        empty_run = ImportRun(
            run_id=run_id,
            source_id=source_id,
            file_name=csv_path.name,
            file_hash=file_hash,
            raw_archive_path=str(archive_path),
            imported_at_utc=now_utc,
            row_count_raw=len(df),
            row_count_accepted=0,
            row_count_rejected=len(rejected_df),
            schema_version=column_map.schema_version,
            status="completed",
            notes="No accepted rows.",
        )
        storage.record_skipped_run(empty_run)
        return ImportSummary(
            run=empty_run,
            detected_headers=headers,
            unmapped_headers=unmapped_headers,
            quarantined_pii_headers=pii_headers,
            rejection_reasons=dict(rejection_counts),
            rejected_samples=rejected_samples,
        )

    fingerprint_columns = [
        mapped[canonical] for canonical in column_map.columns if canonical in mapped
    ]
    fingerprints = _compute_fingerprints_vectorised(valid_df, fingerprint_columns)
    valid_df["__row_fingerprint"] = fingerprints
    valid_df["__occurrence_index"] = (
        valid_df.groupby("__row_fingerprint", sort=False).cumcount() + 1
    )

    proc_type_s = _opt_col(valid_df, mapped, "procedure_type_raw").fillna("")
    tx_class_s = (
        valid_df[mapped["transaction_type_raw"]]
        .map(column_map.transaction_class_map)
        .fillna("unknown")
    )
    dev_status_raw_s = _opt_col(valid_df, mapped, "development_status_raw")
    dev_status_s = dev_status_raw_s.map(column_map.development_status_map).fillna("unknown")

    event_key_series = (
        valid_df[mapped["source_transaction_id"]]
        + "|"
        + valid_df[mapped["transaction_type_raw"]]
        + "|"
        + proc_type_s
    )
    event_prop_counts = event_key_series.groupby(event_key_series, sort=False).transform("size")

    proc_area_s = _opt_num_col(valid_df, mapped, "procedure_area_sqm")
    act_area_s = _opt_num_col(valid_df, mapped, "actual_area_sqm")

    area_eval_df = evaluate_area_and_price_vectorised(
        transaction_value_aed=valid_val,
        transaction_class=tx_class_s,
        event_property_count=event_prop_counts,
        procedure_area_sqm=proc_area_s,
        actual_area_sqm=act_area_s,
        extreme_ratio_threshold=column_map.extreme_area_ratio_threshold,
        procedure_mapping_approved=procedure_mapping_approved,
    )

    if unmapped_headers:
        extra_records = valid_df[unmapped_headers].to_dict(orient="records")
        raw_extra_col = [json.dumps(r, sort_keys=True, ensure_ascii=False) for r in extra_records]
    else:
        raw_extra_col = ["{}"] * len(valid_df)

    tx_id_valid = valid_df[mapped["source_transaction_id"]]

    props_df = pd.DataFrame(
        {
            "row_fingerprint": valid_df["__row_fingerprint"].to_numpy(),
            "occurrence_index": valid_df["__occurrence_index"].to_numpy(dtype=np.int64),
            "event_key": event_key_series.to_numpy(),
            "source_transaction_id": tx_id_valid.to_numpy(),
            "transaction_datetime": valid_dt.to_numpy(),
            "transaction_date": valid_dt.dt.date.to_numpy(),
            "transaction_type_raw": valid_df[mapped["transaction_type_raw"]].to_numpy(),
            "transaction_class": tx_class_s.to_numpy(),
            "procedure_type_raw": proc_type_s.where(proc_type_s != "").to_numpy(),
            "development_status_raw": dev_status_raw_s.to_numpy(),
            "development_status": dev_status_s.to_numpy(),
            "ownership_type_raw": _opt_col(valid_df, mapped, "ownership_type_raw").to_numpy(),
            "usage_raw": _opt_col(valid_df, mapped, "usage_raw").to_numpy(),
            "area_name": valid_df[mapped["area_name"]].to_numpy(),
            "property_type_raw": valid_df[mapped["property_type_raw"]].to_numpy(),
            "property_sub_type_raw": _opt_col(
                valid_df, mapped, "property_sub_type_raw"
            ).to_numpy(),
            "transaction_value_aed": valid_val.to_numpy(dtype=np.float64),
            "procedure_area_sqm": proc_area_s.to_numpy(dtype=np.float64),
            "actual_area_sqm": act_area_s.to_numpy(dtype=np.float64),
            "area_agreement_flag": area_eval_df["area_agreement_flag"].to_numpy(),
            "area_ratio": area_eval_df["area_ratio"].to_numpy(dtype=np.float64),
            "review_flag": area_eval_df["review_flag"].to_numpy(),
            "price_per_sqft": area_eval_df["price_per_sqft"].to_numpy(dtype=np.float64),
            "price_per_sqft_reason": area_eval_df["price_per_sqft_reason"].to_numpy(),
            "rooms_raw": _opt_col(valid_df, mapped, "rooms_raw").to_numpy(),
            "parking_raw": _opt_col(valid_df, mapped, "parking_raw").to_numpy(),
            "nearest_metro": _opt_col(valid_df, mapped, "nearest_metro").to_numpy(),
            "nearest_mall": _opt_col(valid_df, mapped, "nearest_mall").to_numpy(),
            "nearest_landmark": _opt_col(valid_df, mapped, "nearest_landmark").to_numpy(),
            "total_buyer_raw": _opt_col(valid_df, mapped, "total_buyer_raw").to_numpy(),
            "total_seller_raw": _opt_col(valid_df, mapped, "total_seller_raw").to_numpy(),
            "master_project_name": _opt_col(valid_df, mapped, "master_project_name").to_numpy(),
            "project_name": _opt_col(valid_df, mapped, "project_name").to_numpy(),
            "raw_extra": raw_extra_col,
            "source_file_hash": file_hash,
            "source_file_name": csv_path.name,
            "source_row_number": valid_df["__source_row_number"].to_numpy(dtype=np.int64),
            "source_id": source_id,
            "import_run_id": run_id,
            "extracted_at_utc": now_utc,
            "is_synthetic": is_synthetic,
        }
    )

    string_cols = [
        "row_fingerprint",
        "event_key",
        "source_transaction_id",
        "transaction_type_raw",
        "transaction_class",
        "procedure_type_raw",
        "development_status_raw",
        "development_status",
        "ownership_type_raw",
        "usage_raw",
        "area_name",
        "property_type_raw",
        "property_sub_type_raw",
        "area_agreement_flag",
        "review_flag",
        "price_per_sqft_reason",
        "rooms_raw",
        "parking_raw",
        "nearest_metro",
        "nearest_mall",
        "nearest_landmark",
        "total_buyer_raw",
        "total_seller_raw",
        "master_project_name",
        "project_name",
        "raw_extra",
        "source_file_hash",
        "source_file_name",
        "source_id",
        "import_run_id",
    ]
    for col in string_cols:
        props_df[col] = props_df[col].astype("string")

    coverage_start = valid_dt.dt.date.min()
    coverage_end = valid_dt.dt.date.max()

    run = ImportRun(
        run_id=run_id,
        source_id=source_id,
        file_name=csv_path.name,
        file_hash=file_hash,
        raw_archive_path=str(archive_path),
        imported_at_utc=now_utc,
        coverage_start=coverage_start,
        coverage_end=coverage_end,
        row_count_raw=len(df),
        row_count_accepted=len(props_df),
        row_count_rejected=len(rejected_df),
        schema_version=column_map.schema_version,
        status="completed",
        notes=(
            f"Quarantined PII columns: {pii_headers}"
            if pii_headers
            else ""
        ),
    )

    batch_stats = storage.write_import_batch(
        run=run,
        props_df=props_df,
        procedure_mapping_approved=procedure_mapping_approved,
    )
    run.new_property_records = batch_stats["new_property_records"]
    run.new_events = batch_stats["new_events"]
    run.possible_revisions_count = batch_stats["possible_revisions_count"]
    run.coverage_diff_absent_count = batch_stats["coverage_diff_absent_count"]
    run.coverage_diff_new_count = batch_stats["coverage_diff_new_count"]

    return ImportSummary(
        run=run,
        detected_headers=headers,
        unmapped_headers=unmapped_headers,
        quarantined_pii_headers=pii_headers,
        rejection_reasons=dict(rejection_counts),
        rejected_samples=rejected_samples,
        extreme_area_ratio_count=int(area_eval_df["review_flag"].notna().sum()),
        event_inconsistent_count=batch_stats["event_inconsistent_count"],
        linked_cross_group_events_count=batch_stats["linked_cross_group_events_count"],
        parquet_path=batch_stats["parquet_path"],
    )
