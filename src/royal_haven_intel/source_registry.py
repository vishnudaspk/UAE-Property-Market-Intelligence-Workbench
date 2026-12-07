"""Source registry loader and legal/permission gate enforcement."""

from __future__ import annotations

from pathlib import Path

from royal_haven_intel.config import load_yaml_file
from royal_haven_intel.models import SourceRecord


class SourcePermissionError(PermissionError):
    """Raised when a source is missing, blocked, or fails legal/permission checks."""


class SourceRegistry:
    """Registry of approved and blocked data sources."""

    def __init__(self, sources: dict[str, SourceRecord]) -> None:
        self._sources = sources

    @classmethod
    def from_yaml(cls, path: Path) -> SourceRegistry:
        """Load source records from a YAML file."""
        raw = load_yaml_file(path)
        items = raw.get("sources")
        if not isinstance(items, list):
            raise ValueError(f"'sources' must be a list in {path}")
        records: dict[str, SourceRecord] = {}
        for item in items:
            record = SourceRecord.model_validate(item)
            if record.source_id in records:
                raise ValueError(f"Duplicate source_id in registry: {record.source_id}")
            records[record.source_id] = record
        return cls(records)

    def list_sources(self) -> list[SourceRecord]:
        """Return all registered sources."""
        return list(self._sources.values())

    def get(self, source_id: str) -> SourceRecord:
        """Return a source record by ID or raise SourcePermissionError."""
        if source_id not in self._sources:
            raise SourcePermissionError(
                f"Source '{source_id}' is not registered in sources.yaml."
            )
        return self._sources[source_id]

    def require_active(self, source_id: str) -> SourceRecord:
        """Verify that a source exists, is active, and disallows personal data."""
        record = self.get(source_id)
        if record.status != "active":
            raise SourcePermissionError(
                f"Source '{source_id}' is not active (status={record.status}). "
                "Update sources.yaml only after legal/permission review."
            )
        if record.personal_data_allowed:
            raise SourcePermissionError(
                f"Source '{source_id}' has personal_data_allowed=true, which is prohibited in MVP."
            )
        return record
