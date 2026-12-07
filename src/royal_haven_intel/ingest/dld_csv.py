"""Manual DLD Transactions CSV inspector and YAML-mapped importer."""

from __future__ import annotations

import logging
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pandas as pd

from royal_haven_intel.config import DLDColumnMapConfig
from royal_haven_intel.models import (
    CSVInspectionResult,
    ImportRun,
    ImportSummary,
    RejectedRow,
    TransactionRow,
)
from royal_haven_intel.source_registry import SourceRegistry
from royal_haven_intel.storage import WarehouseStorage, archive_raw_file, compute_sha256
from royal_haven_intel.transform.units import (
    compute_price_per_sqft,
    select_chosen_area_sqm,
    sqm_to_sqft,
)

logger = logging.getLogger(__name__)

REQUIRED_CANONICAL_FIELDS = (
    "source_transaction_id",
    "transaction_date",
    "transaction_type_raw",
    "area_name",
    "property_type_raw",
    "amount_aed",
)


def _find_pii_headers(headers: list[str], patterns: list[str]) -> list[str]:
    """Identify any CSV headers matching configured PII substrings."""
    lowered_patterns = [p.lower() for p in patterns]
    matched: list[str] = []
    for header in headers:
        h_lower = header.strip().lower()
        if any(pat in h_lower for pat in lowered_patterns):
            matched.append(header)
    return matched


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


def _parse_date(raw_value: str, formats: list[str]) -> date:
    """Parse a date string explicitly using configured formats."""
    text = raw_value.strip()
    if not text:
        raise ValueError("Empty transaction_date")
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    # Try ISO format fallback (e.g. 2026-01-15T00:00:00)
    try:
        return datetime.fromisoformat(text).date()
    except ValueError as exc:
        raise ValueError(f"Unrecognised date format: '{text}'") from exc


def _parse_optional_positive_float(raw_value: str | None, field_name: str) -> float | None:
    """Parse an optional float; reject non-numeric or non-positive values if present."""
    if raw_value is None:
        return None
    cleaned = raw_value.strip().replace(",", "")
    if cleaned == "" or cleaned.lower() in {"na", "n/a", "null", "none"}:
        return None
    try:
        val = float(cleaned)
    except ValueError as exc:
        raise ValueError(f"Invalid numeric value for {field_name}: '{raw_value}'") from exc
    if val <= 0:
        raise ValueError(f"{field_name} must be positive, got {val}")
    return val


def _clean_optional_str(raw_value: str | None) -> str | None:
    """Return stripped string or None if empty."""
    if raw_value is None:
        return None
    text = raw_value.strip()
    return text if text else None


def import_dld_csv(
    csv_path: Path,
    source_id: str,
    registry: SourceRegistry,
    column_map: DLDColumnMapConfig,
    storage: WarehouseStorage,
    raw_dir: Path,
    is_synthetic: bool = False,
) -> ImportSummary:
    """Import a manually downloaded DLD CSV file into DuckDB and Parquet."""
    registry.require_active(source_id)

    if not csv_path.exists():
        raise FileNotFoundError(f"CSV file not found: {csv_path}")

    inspection = inspect_csv(csv_path, column_map)
    if inspection.quarantined_pii_headers:
        logger.warning(
            "Quarantined PII columns from %s: %s",
            csv_path.name,
            inspection.quarantined_pii_headers,
        )

    missing_required = [
        f for f in REQUIRED_CANONICAL_FIELDS if f not in inspection.mapped_columns
    ]
    if missing_required:
        raise ValueError(
            f"Missing required mapped columns in {csv_path.name}: {missing_required}. "
            f"Detected headers: {inspection.detected_headers}"
        )

    file_hash = compute_sha256(csv_path)
    now_utc = datetime.now(UTC)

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
            superseded_rows=0,
            schema_version=column_map.schema_version,
            status="skipped_duplicate",
            notes=f"Identical SHA-256 already imported in run {existing_run.run_id}",
        )
        storage.record_skipped_run(skipped_run)
        return ImportSummary(
            run=skipped_run,
            detected_headers=inspection.detected_headers,
            quarantined_pii_headers=inspection.quarantined_pii_headers,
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

    df = pd.read_csv(
        csv_path,
        encoding=column_map.encoding,
        sep=column_map.delimiter,
        dtype=str,
        keep_default_na=False,
    )
    # Drop quarantined PII columns immediately before row processing
    if inspection.quarantined_pii_headers:
        df = df.drop(columns=inspection.quarantined_pii_headers, errors="ignore")

    run_id = str(uuid4())
    mapped = inspection.mapped_columns
    accepted_rows: list[TransactionRow] = []
    rejected_samples: list[RejectedRow] = []
    reason_counts: Counter[str] = Counter()

    def _get(row_dict: dict[str, Any], canonical: str) -> str | None:
        col = mapped.get(canonical)
        if col is None:
            return None
        val = row_dict.get(col)
        return str(val) if val is not None else None

    for idx, record in enumerate(df.to_dict(orient="records"), start=1):
        row_dict = {str(k): v for k, v in record.items()}
        tx_id = _clean_optional_str(_get(row_dict, "source_transaction_id"))
        try:
            if not tx_id:
                raise ValueError("Missing source_transaction_id")

            tx_date = _parse_date(_get(row_dict, "transaction_date") or "", column_map.date_formats)
            tx_type = _clean_optional_str(_get(row_dict, "transaction_type_raw"))
            if not tx_type:
                raise ValueError("Missing transaction_type_raw")

            area_name = _clean_optional_str(_get(row_dict, "area_name"))
            if not area_name:
                raise ValueError("Missing area_name")

            prop_type = _clean_optional_str(_get(row_dict, "property_type_raw"))
            if not prop_type:
                raise ValueError("Missing property_type_raw")

            amount_aed = _parse_optional_positive_float(_get(row_dict, "amount_aed"), "amount_aed")
            if amount_aed is None:
                raise ValueError("Missing amount_aed")

            tx_size_sqm = _parse_optional_positive_float(
                _get(row_dict, "transaction_size_sqm"), "transaction_size_sqm"
            )
            prop_size_sqm = _parse_optional_positive_float(
                _get(row_dict, "property_size_sqm"), "property_size_sqm"
            )
            chosen_area_sqm = select_chosen_area_sqm(
                transaction_size_sqm=tx_size_sqm,
                property_size_sqm=prop_size_sqm,
                chosen_area_field=column_map.chosen_area_field,
            )
            chosen_area_sqft = sqm_to_sqft(chosen_area_sqm)
            ppsf = compute_price_per_sqft(amount_aed, chosen_area_sqm)

            accepted_rows.append(
                TransactionRow(
                    source_transaction_id=tx_id,
                    transaction_date=tx_date,
                    transaction_type_raw=tx_type,
                    transaction_sub_type_raw=_clean_optional_str(
                        _get(row_dict, "transaction_sub_type_raw")
                    ),
                    registration_type_raw=_clean_optional_str(
                        _get(row_dict, "registration_type_raw")
                    ),
                    transaction_class="unknown",
                    area_name=area_name,
                    project_name=_clean_optional_str(_get(row_dict, "project_name")),
                    master_project_name=_clean_optional_str(_get(row_dict, "master_project_name")),
                    property_type_raw=prop_type,
                    property_sub_type_raw=_clean_optional_str(
                        _get(row_dict, "property_sub_type_raw")
                    ),
                    amount_aed=amount_aed,
                    transaction_size_sqm=tx_size_sqm,
                    property_size_sqm=prop_size_sqm,
                    chosen_area_sqm=chosen_area_sqm,
                    chosen_area_sqft=chosen_area_sqft,
                    price_per_sqft=ppsf,
                    rooms_raw=_clean_optional_str(_get(row_dict, "rooms_raw")),
                    nearby_landmarks=_clean_optional_str(_get(row_dict, "nearby_landmarks")),
                    source_id=source_id,
                    import_run_id=run_id,
                    extracted_at_utc=now_utc,
                    is_synthetic=is_synthetic,
                    is_current=True,
                    superseded_by_run_id=None,
                )
            )
        except ValueError as exc:
            reason = str(exc)
            reason_counts[reason] += 1
            if len(rejected_samples) < 25:
                rejected_samples.append(
                    RejectedRow(row_number=idx, source_transaction_id=tx_id, reason=reason)
                )

    coverage_start = min((r.transaction_date for r in accepted_rows), default=None)
    coverage_end = max((r.transaction_date for r in accepted_rows), default=None)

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
        row_count_accepted=len(accepted_rows),
        row_count_rejected=sum(reason_counts.values()),
        superseded_rows=0,
        schema_version=column_map.schema_version,
        status="completed",
        notes=(
            f"Quarantined PII columns: {inspection.quarantined_pii_headers}"
            if inspection.quarantined_pii_headers
            else ""
        ),
    )

    superseded_count, parquet_path = storage.write_import_batch(run=run, rows=accepted_rows)
    run.superseded_rows = superseded_count

    return ImportSummary(
        run=run,
        detected_headers=inspection.detected_headers,
        quarantined_pii_headers=inspection.quarantined_pii_headers,
        rejection_reasons=dict(reason_counts),
        rejected_samples=rejected_samples,
        parquet_path=parquet_path,
    )
