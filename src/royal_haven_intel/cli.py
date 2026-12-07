"""Typer CLI for Royal Haven LLC UAE Property Market Intelligence Workbench."""

from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path
from typing import Annotated

import typer

from royal_haven_intel.config import (
    DLDColumnMapConfig,
    get_procedure_mapping_status,
    get_settings,
    load_dld_column_map,
    procedure_mapping_is_approved,
)
from royal_haven_intel.ingest.dld_csv import (
    import_dld_csv,
    inspect_csv,
    prepare_overlap_check_rows,
)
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


def rebuild_warehouse_from_raw(
    raw_dir: Path,
    db_path: Path,
    parquet_dir: Path,
    registry: SourceRegistry,
    column_map: DLDColumnMapConfig,
    include_synthetic: bool = False,
    procedure_mapping_approved: bool = False,
) -> dict[str, int]:
    """Replay all archived raw CSVs under raw_dir into a fresh DuckDB/Parquet store."""
    if db_path.exists():
        db_path.unlink()
    if parquet_dir.exists():
        shutil.rmtree(parquet_dir)

    storage = WarehouseStorage(db_path=db_path, parquet_dir=parquet_dir)
    if not raw_dir.exists():
        return {"replayed_files": 0, **storage.get_status()}

    raw_files = sorted(raw_dir.glob("*/*/*.csv"))
    replayed = 0
    for raw_file in raw_files:
        source_id = raw_file.parent.parent.name
        is_syn = source_id == "synthetic_test_fixture"
        if is_syn and not include_synthetic:
            continue
        import_dld_csv(
            csv_path=raw_file,
            source_id=source_id,
            registry=registry,
            column_map=column_map,
            storage=storage,
            raw_dir=raw_dir,
            is_synthetic=is_syn,
            procedure_mapping_approved=procedure_mapping_approved,
        )
        replayed += 1

    return {"replayed_files": replayed, **storage.get_status()}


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
        typer.echo(f"Unmapped headers (preserved in raw_extra): {result.unmapped_headers}")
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
    t0 = time.perf_counter()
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
            procedure_mapping_approved=procedure_mapping_is_approved(
                settings.procedure_mapping_config_path
            ),
        )
    except (SourcePermissionError, FileNotFoundError, ValueError) as exc:
        typer.secho(f"Error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    elapsed = time.perf_counter() - t0
    run = summary.run
    typer.echo(f"Run ID: {run.run_id} ({elapsed:.2f}s)")
    typer.echo(f"Status: {run.status} | Source: {run.source_id} | Synthetic: {synthetic}")
    typer.echo(f"SHA-256: {run.file_hash}")
    typer.echo(f"Raw archive: {run.raw_archive_path}")
    if summary.unmapped_headers:
        typer.echo(f"Unmapped headers (preserved in raw_extra): {summary.unmapped_headers}")
    if summary.quarantined_pii_headers:
        typer.echo(f"Quarantined PII headers: {summary.quarantined_pii_headers}")
    typer.echo(
        f"Counts -> raw: {run.row_count_raw} | accepted: {run.row_count_accepted} | "
        f"rejected: {run.row_count_rejected} | new_properties: {run.new_property_records} | "
        f"new_events: {run.new_events}"
    )
    typer.echo(
        f"Review -> extreme_area_ratio: {summary.extreme_area_ratio_count} | "
        f"event_inconsistent: {summary.event_inconsistent_count} | "
        f"linked_cross_group_events: {summary.linked_cross_group_events_count} | "
        f"possible_revisions: {run.possible_revisions_count} | "
        f"coverage_diff(absent/new): {run.coverage_diff_absent_count}/{run.coverage_diff_new_count}"
    )
    if summary.rejection_reasons:
        typer.echo("Rejection reasons:")
        for reason, count in summary.rejection_reasons.items():
            typer.echo(f"  - {reason}: {count}")
    if summary.parquet_path:
        typer.echo(f"Parquet snapshot: {summary.parquet_path}")


@app.command("overlap-check")
def overlap_check_cmd(
    csv_path: Annotated[Path, typer.Argument(help="CSV to compare without importing.")],
    source_id: Annotated[
        str,
        typer.Option("--source-id", help="Registered source_id to compare against."),
    ] = "dld_transactions_manual",
) -> None:
    """Dry-run an overlap comparison without writing to the warehouse or import history."""
    settings = get_settings()
    registry = SourceRegistry.from_yaml(settings.sources_config_path)
    column_map = load_dld_column_map(settings.dld_column_map_path)
    try:
        registry.require_active(source_id)
        incoming, coverage_start, coverage_end = prepare_overlap_check_rows(csv_path, column_map)
        report = WarehouseStorage.preview_overlap(
            db_path=settings.warehouse_path,
            source_id=source_id,
            incoming_rows=incoming,
            coverage_start=coverage_start,
            coverage_end=coverage_end,
        )
    except (SourcePermissionError, FileNotFoundError, ValueError) as exc:
        typer.secho(f"Error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(f"File: {csv_path}")
    typer.echo(f"Source: {source_id}")
    typer.echo(f"Rows already present: {report['rows_already_present']}")
    typer.echo(f"New rows: {report['new_rows']}")
    typer.echo(f"Possible revisions (flagged, not applied): {report['possible_revisions']}")
    typer.echo(
        "Coverage diff (absent_from_new_file/new_in_overlapping_range): "
        f"{report['coverage_diff_absent']}/{report['coverage_diff_new']}"
    )
    typer.echo("Read-only: warehouse, import history, manifests, and source files unchanged.")


@app.command("rebuild-warehouse")
def rebuild_warehouse_cmd(
    include_synthetic: Annotated[
        bool,
        typer.Option("--include-synthetic", help="Include archived synthetic fixtures."),
    ] = False,
) -> None:
    """Replay all archived files in data/raw/ into a fresh DuckDB/Parquet warehouse."""
    _configure_logging()
    t0 = time.perf_counter()
    settings = get_settings()
    registry = SourceRegistry.from_yaml(settings.sources_config_path)
    column_map = load_dld_column_map(settings.dld_column_map_path)
    stats = rebuild_warehouse_from_raw(
        raw_dir=settings.raw_dir,
        db_path=settings.warehouse_path,
        parquet_dir=settings.parquet_dir,
        registry=registry,
        column_map=column_map,
        include_synthetic=include_synthetic,
        procedure_mapping_approved=procedure_mapping_is_approved(
            settings.procedure_mapping_config_path
        ),
    )
    elapsed = time.perf_counter() - t0
    typer.echo(f"Warehouse rebuilt in {elapsed:.2f}s from {stats['replayed_files']} raw file(s).")
    typer.echo(
        f"  source_rows:               {stats['source_rows']}\n"
        f"  transaction_events:        {stats['transaction_events']} "
        f"(multi_property: {stats['multi_property_events']})\n"
        f"  transaction_properties:    {stats['transaction_properties']}\n"
        f"  review_event_inconsistent: {stats['review_event_inconsistent']}\n"
        f"  review_linked_cross_group_events: {stats['review_linked_cross_group_events']}\n"
        f"  review_possible_revisions: {stats['review_possible_revisions']}\n"
        f"  review_extreme_area_ratios:{stats['review_extreme_area_ratios']}\n"
        f"  review_coverage_diff:      {stats['review_coverage_diff']}"
    )


@app.command("status")
def status_cmd() -> None:
    """Show current DuckDB warehouse and review-table counts."""
    settings = get_settings()
    storage = WarehouseStorage(db_path=settings.warehouse_path, parquet_dir=settings.parquet_dir)
    stats = storage.get_status()
    typer.echo(
        f"Warehouse: {settings.warehouse_path}\n"
        f"  import_runs:               {stats['import_runs']}\n"
        f"  source_rows:               {stats['source_rows']}\n"
        f"  transaction_events:        {stats['transaction_events']} "
        f"(multi_property: {stats['multi_property_events']})\n"
        f"  transaction_properties:    {stats['transaction_properties']}\n"
        f"  synthetic_rows:            {stats['synthetic_rows']}\n"
        f"  review_event_inconsistent: {stats['review_event_inconsistent']}\n"
        f"  review_linked_cross_group_events: {stats['review_linked_cross_group_events']}\n"
        f"  review_possible_revisions: {stats['review_possible_revisions']}\n"
        f"  review_extreme_area_ratios:{stats['review_extreme_area_ratios']}\n"
        f"  review_coverage_diff:      {stats['review_coverage_diff']}\n"
        f"  procedure_mapping_status:  "
        f"{get_procedure_mapping_status(settings.procedure_mapping_config_path)}"
    )


if __name__ == "__main__":
    app()
