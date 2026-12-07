"""Configuration loading and path resolution for Royal Haven Intel."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field


class Settings(BaseModel):
    """Runtime paths and configuration settings."""

    project_root: Path
    data_dir: Path
    config_dir: Path
    warehouse_path: Path

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def staging_dir(self) -> Path:
        return self.data_dir / "staging"

    @property
    def parquet_dir(self) -> Path:
        return self.data_dir / "warehouse" / "parquet"

    @property
    def samples_dir(self) -> Path:
        return self.data_dir / "samples"

    @property
    def reports_dir(self) -> Path:
        return self.data_dir / "reports"

    @property
    def sources_config_path(self) -> Path:
        return self.config_dir / "sources.yaml"

    @property
    def dld_column_map_path(self) -> Path:
        return self.config_dir / "dld_column_map.yaml"

    @property
    def procedure_mapping_config_path(self) -> Path:
        return self.config_dir / "procedure_mapping.yaml"


class DLDColumnMapConfig(BaseModel):
    """YAML-driven column mapping and parsing rules for DLD CSV exports."""

    schema_version: str
    encoding: str = "utf-8-sig"
    delimiter: str = ","
    datetime_formats: list[str] = Field(min_length=1)
    event_key_columns: list[str] = Field(min_length=1)
    extreme_area_ratio_threshold: float = Field(default=5.0, gt=1.0)
    transaction_class_map: dict[str, str] = Field(default_factory=dict)
    development_status_map: dict[str, str] = Field(default_factory=dict)
    columns: dict[str, list[str]]
    pii_column_patterns: list[str] = Field(default_factory=list)


def get_settings(project_root: Path | None = None) -> Settings:
    """Resolve runtime settings from environment variables or defaults."""
    root = (project_root or Path.cwd()).resolve()
    data_dir = Path(os.environ.get("RH_DATA_DIR", root / "data"))
    if not data_dir.is_absolute():
        data_dir = (root / data_dir).resolve()

    config_dir = Path(os.environ.get("RH_CONFIG_DIR", root / "config"))
    if not config_dir.is_absolute():
        config_dir = (root / config_dir).resolve()

    warehouse_path = Path(
        os.environ.get("RH_WAREHOUSE_PATH", data_dir / "warehouse" / "market_intel.duckdb")
    )
    if not warehouse_path.is_absolute():
        warehouse_path = (root / warehouse_path).resolve()

    return Settings(
        project_root=root,
        data_dir=data_dir,
        config_dir=config_dir,
        warehouse_path=warehouse_path,
    )


def load_yaml_file(path: Path) -> dict[str, Any]:
    """Load a YAML file and ensure the top-level value is a mapping."""
    if not path.exists():
        raise FileNotFoundError(f"Configuration file not found: {path}")
    with path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"Expected mapping at top level of {path}")
    return data


def load_dld_column_map(path: Path) -> DLDColumnMapConfig:
    """Load and validate the DLD column mapping configuration."""
    raw = load_yaml_file(path)
    return DLDColumnMapConfig.model_validate(raw)


def get_procedure_mapping_status(path: Path) -> str:
    """Return the configured procedure-mapping status, or MISSING when absent."""
    raw = load_yaml_file(path)
    status = raw.get("status")
    return status.strip() if isinstance(status, str) else "MISSING"


def procedure_mapping_is_approved(path: Path) -> bool:
    """Return whether procedure classifications have an explicit APPROVED status."""
    return get_procedure_mapping_status(path) == "APPROVED"
