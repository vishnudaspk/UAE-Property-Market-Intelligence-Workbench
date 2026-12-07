# Royal Haven LLC — UAE Property Market Intelligence Workbench (MVP)

Internal, evidence-backed market research and decision-support workbench for a UAE off-plan real-estate advisor.

> **Scope & Compliance:** This is **not** a lead-scraping tool. It does not collect, infer, or export owner/investor personal contact data, and does not scrape Bayut, Property Finder, or CAPTCHA-protected portals.

## Milestone 1 Capabilities
- **Source Registry (`config/sources.yaml`)**: Legal/permission gate enforcing source metadata and `personal_data_allowed: false` before ingestion.
- **YAML-Driven DLD CSV Importer (`config/dld_column_map.yaml`)**: Inspects and prints detected CSV headers before mapping, parses dates to ISO-8601, converts `sqm` to `sqft` (`1 sqm = 10.7639104167 sqft`), and validates positive price/size without guessing unverified off-plan/ready classifications.
- **PII Quarantine**: Automatically detects and excludes unexpected personal-data columns from the warehouse.
- **Immutable Raw Archival & Idempotent Versioning**: Archives every imported file unchanged under `data/raw/{source_id}/{YYYY-MM-DD}/`, logs SHA-256 hashes in DuckDB (`import_runs`), skips identical re-imports, and supersedes corrected rows on overlapping re-imports without losing history.
- **Local Warehouse**: DuckDB (`data/warehouse/market_intel.duckdb`) + immutable Parquet snapshots.

## Setup (Windows / PowerShell)

```powershell
# 1. Sync virtual environment (Python 3.11)
uv sync

# 2. Verify tests, linter, and type checker
uv run pytest
uv run ruff check src tests
uv run mypy src
```

## CLI Usage

```powershell
# List configured sources and their permission status
uv run rh-intel sources

# Inspect detected headers and row count of a CSV before importing
uv run rh-intel inspect-csv tests/fixtures/synthetic_dld_transactions.csv

# Import a DLD Transactions CSV (synthetic or manual official export)
uv run rh-intel import-dld tests/fixtures/synthetic_dld_transactions.csv --source-id synthetic_test_fixture --synthetic

# Check warehouse status and import manifest
uv run rh-intel status
```

## Refresh Instructions
1. Manually download the official DLD Transactions CSV export from [DLD Open Data](https://dubailand.gov.ae/en/open-data/real-estate-data/).
2. Place the file in `data/samples/` (gitignored).
3. Run `uv run rh-intel inspect-csv data/samples/<file>.csv` to verify headers against `config/dld_column_map.yaml`.
4. Run `uv run rh-intel import-dld data/samples/<file>.csv --source-id dld_transactions_manual`.

## Data Dictionary (Placeholder — Milestone 1)
- `transaction_class`: Preserved as `unknown` until official DLD `Transaction Type` / `Registration Type` definitions are verified against a real export in Milestone 2.
- `transaction_size_sqm` vs `property_size_sqm`: Stored as separate columns; never silently substituted. `price_per_sqft` uses the explicitly configured `chosen_area_field` in `config/dld_column_map.yaml`.

## Known Limitations (Milestone 1)
- Built and tested against synthetic fixtures (`is_synthetic = true`) pending a real DLD CSV sample in `data/samples/`.
- No ADREC, rent, project snapshot, or Streamlit dashboard modules yet (Milestones 2–4).
