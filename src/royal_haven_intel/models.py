"""Pydantic domain and pipeline models for Milestone 1."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field


class SourceRecord(BaseModel):
    """Legal/permission gate record for a data source."""

    source_id: str = Field(min_length=1)
    source_name: str = Field(min_length=1)
    owner: str = Field(min_length=1)
    canonical_url: str = Field(min_length=1)
    access_method: Literal["manual_upload", "public_download", "licensed_api", "permitted_html"]
    terms_reviewed_at: str = Field(min_length=1)
    permission_reference: str = Field(min_length=1)
    permitted_use: str = Field(min_length=1)
    refresh_frequency: str = Field(min_length=1)
    rate_limit_note: str = Field(min_length=1)
    personal_data_allowed: bool = False
    status: Literal["active", "blocked_pending_review", "disabled"]


class ImportRun(BaseModel):
    """Audit record for a single file import attempt."""

    run_id: str
    source_id: str
    file_name: str
    file_hash: str
    raw_archive_path: str
    imported_at_utc: datetime
    coverage_start: date | None = None
    coverage_end: date | None = None
    row_count_raw: int = 0
    row_count_accepted: int = 0
    row_count_rejected: int = 0
    superseded_rows: int = 0
    schema_version: str
    status: Literal["completed", "skipped_duplicate", "failed"]
    notes: str = ""


class TransactionRow(BaseModel):
    """Normalised transaction row stored in DuckDB and Parquet."""

    source_transaction_id: str
    transaction_date: date
    transaction_type_raw: str
    transaction_sub_type_raw: str | None = None
    registration_type_raw: str | None = None
    transaction_class: str = "unknown"
    area_name: str
    project_name: str | None = None
    master_project_name: str | None = None
    property_type_raw: str
    property_sub_type_raw: str | None = None
    amount_aed: float = Field(gt=0)
    transaction_size_sqm: float | None = Field(default=None, gt=0)
    property_size_sqm: float | None = Field(default=None, gt=0)
    chosen_area_sqm: float = Field(gt=0)
    chosen_area_sqft: float = Field(gt=0)
    price_per_sqft: float = Field(gt=0)
    rooms_raw: str | None = None
    nearby_landmarks: str | None = None
    source_id: str
    import_run_id: str
    extracted_at_utc: datetime
    is_synthetic: bool = False
    is_current: bool = True
    superseded_by_run_id: str | None = None


class RejectedRow(BaseModel):
    """A rejected source row with explicit reason(s) for auditability."""

    row_number: int
    source_transaction_id: str | None = None
    reason: str


class CSVInspectionResult(BaseModel):
    """Result of inspecting a CSV file's headers before mapping."""

    file_path: str
    encoding: str
    row_count: int
    detected_headers: list[str]
    mapped_columns: dict[str, str]
    unmapped_headers: list[str]
    quarantined_pii_headers: list[str]


class ImportSummary(BaseModel):
    """Summary returned by an import operation."""

    run: ImportRun
    detected_headers: list[str]
    quarantined_pii_headers: list[str]
    rejection_reasons: dict[str, int]
    rejected_samples: list[RejectedRow]
    parquet_path: str | None = None
