"""Typer CLI for Royal Haven LLC UAE Property Market Intelligence Workbench."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Annotated

import typer

from royal_haven_intel.config import get_settings, load_dld_column_map
from royal_haven_intel.ingest.dld_csv import import_dld_csv, inspect_csv
from royal_haven_intel.source_registry import SourcePermissionError, SourceRegistry
from royal_haven_intel.storage import WarehouseStorage

app = typer.Typer(
    name="rh-intel",
    help="Royal Haven LLC — UAE Property Market Intelligence Workbench CLI.",
    no_args_is_help=True,
)


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


@app.command("sources")
def list_sources() -> None:
    """List all configured data sources and their permission status."""
    settings = get_settings()
    registry = SourceRegistry.from_yaml(settings.sources_config_path)
    for src in registry.list_sources():
        typer.echo(
            f"- {src.source_id}: status={src.status} | access={src.access_method} | "
            f"personal_data_allowed={src.personal_data_allowed} | url={src.canonical_url}"
        )


@app.command("inspect-csv")
def inspect_csv_cmd(
    csv_path: Annotated[Path, typer.Argument(help="Path to a manually downloaded CSV file.")],
) -> None:
    """Print detected CSV headers, row count, and column-map coverage before importing."""
    settings = get_settings()
    column_map = load_dld_column_map(settings.dld_column_map_path)
    try:
        result = inspect_csv(csv_path=csv_path, column_map=column_map)
    except (FileNotFoundError, ValueError) as exc:
        typer.secho(f"Error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(f"File: {result.file_path}")
    typer.echo(f"Encoding: {result.encoding} | Rows: {result.row_count}")
    typer.echo(f"Detected headers ({len(result.detected_headers)}):")
    for header in result.detected_headers:
        typer.echo(f"  - {header}")
    typer.echo(f"Mapped columns ({len(result.mapped_columns)}):")
    for canonical, actual in result.mapped_columns.items():
        typer.echo(f"  {canonical} <- {actual}")
    if result.unmapped_headers:
        typer.echo(f"Unmapped headers: {result.unmapped_headers}")
    if result.quarantined_pii_headers:
        typer.echo(f"WARNING - Quarantined PII headers: {result.quarantined_pii_headers}")


@app.command("import-dld")
def import_dld_cmd(
    csv_path: Annotated[Path, typer.Argument(help="Path to the DLD Transactions CSV file.")],
    source_id: Annotated[
        str,
        typer.Option("--source-id", help="Registered source_id from config/sources.yaml."),
    ] = "dld_transactions_manual",
    synthetic: Annotated[
        bool,
        typer.Option(
            "--synthetic",
            help="Mark imported rows as is_synthetic=true (for test fixtures only).",
        ),
    ] = False,
) -> None:
    """Import a DLD Transactions CSV into DuckDB and Parquet with full audit logging."""
    _configure_logging()
    settings = get_settings()
    registry = SourceRegistry.from_yaml(settings.sources_config_path)
    column_map = load_dld_column_map(settings.dld_column_map_path)
    storage = WarehouseStorage(db_path=settings.warehouse_path, parquet_dir=settings.parquet_dir)

    try:
        summary = import_dld_csv(
            csv_path=csv_path,
            source_id=source_id,
            registry=registry,
            column_map=column_map,
            storage=storage,
            raw_dir=settings.raw_dir,
            is_synthetic=synthetic,
        )
    except (SourcePermissionError, FileNotFoundError, ValueError) as exc:
        typer.secho(f"Error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    run = summary.run
    typer.echo(f"Run ID: {run.run_id}")
    typer.echo(f"Status: {run.status} | Source: {run.source_id} | Synthetic: {synthetic}")
    typer.echo(f"SHA-256: {run.file_hash}")
    typer.echo(f"Raw archive: {run.raw_archive_path}")
    typer.echo(f"Detected headers: {summary.detected_headers}")
    if summary.quarantined_pii_headers:
        typer.echo(f"Quarantined PII headers: {summary.quarantined_pii_headers}")
    typer.echo(
        f"Counts -> raw: {run.row_count_raw} | accepted: {run.row_count_accepted} | "
        f"rejected: {run.row_count_rejected} | superseded: {run.superseded_rows}"
    )
    if summary.rejection_reasons:
        typer.echo("Rejection reasons:")
        for reason, count in summary.rejection_reasons.items():
            typer.echo(f"  - {reason}: {count}")
    if summary.parquet_path:
        typer.echo(f"Parquet snapshot: {summary.parquet_path}")


@app.command("status")
def status_cmd() -> None:
    """Show current DuckDB warehouse and import manifest counts."""
    settings = get_settings()
    storage = WarehouseStorage(db_path=settings.warehouse_path, parquet_dir=settings.parquet_dir)
    stats = storage.get_status()
    typer.echo(
        f"Warehouse: {settings.warehouse_path}\n"
        f"  import_runs:     {stats['import_runs']}\n"
        f"  total_rows:      {stats['total_rows']}\n"
        f"  current_rows:    {stats['current_rows']}\n"
        f"  superseded_rows: {stats['superseded_rows']}\n"
        f"  synthetic_rows:  {stats['synthetic_rows']}"
    )


if __name__ == "__main__":
    app()
