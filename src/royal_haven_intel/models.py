"""Pydantic domain and pipeline models for Milestone 1.2."""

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
    new_property_records: int = 0
    new_events: int = 0
    possible_revisions_count: int = 0
    coverage_diff_absent_count: int = 0
    coverage_diff_new_count: int = 0
    schema_version: str
    status: Literal["completed", "skipped_duplicate", "failed"]
    notes: str = ""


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
    unmapped_headers: list[str]
    quarantined_pii_headers: list[str]
    rejection_reasons: dict[str, int]
    rejected_samples: list[RejectedRow]
    extreme_area_ratio_count: int = 0
    event_inconsistent_count: int = 0
    linked_cross_group_events_count: int = 0
    parquet_path: str | None = None
