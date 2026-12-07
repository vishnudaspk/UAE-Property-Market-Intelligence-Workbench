# Royal Haven LLC — UAE Property Market Intelligence Workbench (MVP)

Internal, evidence-backed market research and decision-support workbench for a UAE off-plan real-estate advisor.

> **Scope & Compliance:** This is **not** a lead-scraping tool. It does not collect, infer, or export owner/investor personal contact data, and does not scrape Bayut, Property Finder, or CAPTCHA-protected portals.

## Milestone 1.2 Capabilities
- **Source Registry (`config/sources.yaml`)**: Legal/permission gate enforcing source metadata and `personal_data_allowed: false` before ingestion.
- **Two-Level Data Model (`transaction_events` + `transaction_properties`)**: Preserves every property-level row without collapsing or dropping multi-property events (such as portfolio mortgages), while separating event-level counts (`sale_events`) from property-level counts (`sale_property_records`).
- **Fingerprint Idempotency (`row_fingerprint`, `occurrence_index`)**: Hashes all trimmed non-PII source values; preserves identical duplicate rows via `occurrence_index`; skips identical file re-imports; adds only new identities on overlapping imports.
- **Non-Destructive Review Tables**: Flags `review_event_inconsistent`, `review_possible_revisions`, `review_extreme_area_ratios` (`>5x`), and `review_coverage_diff` without auto-overwriting or deleting rows.
- **Strict AED/sqft Rules**: `price_per_sqft` is computed **only** for single-property `Sales` where `PROCEDURE_AREA` and `ACTUAL_AREA` agree; mortgages, gifts, multi-property events, and differing/missing areas remain `NULL` with explicit reason codes.
- **Derived Warehouse Rebuild**: `rh-intel rebuild-warehouse` replays `data/raw/` into a fresh DuckDB/Parquet warehouse.

## Setup (Windows / PowerShell)

```powershell
# 1. Sync virtual environment (Python 3.11)
uv sync

# 2. Verify tests, linter, and type checker
uv run pytest -v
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

# Rebuild DuckDB/Parquet from archived files in data/raw/
uv run rh-intel rebuild-warehouse

# Check warehouse and review-table counts
uv run rh-intel status
```

## Documentation
- [Data Dictionary](docs/data_dictionary.md)
- [Area Field Analysis (`PROCEDURE_AREA` vs `ACTUAL_AREA`)](docs/area_field_analysis.md)
- [Unverified Procedure Grouping](config/procedure_mapping.yaml)

## Known Limitations (Milestone 1.2)
- `event_key` (`TRANSACTION_NUMBER|GROUP_EN|PROCEDURE_EN|INSTANCE_DATE`) and `config/procedure_mapping.yaml` are marked `UNVERIFIED` pending official DLD definitions.
- Multi-property events carry repeated `TRANS_VALUE` on every row in the 6-month sample; event-level value is set to `NULL` (`unknown_multi_property`) until confirmed.
- No ADREC, rent, project snapshot, or Streamlit dashboard modules yet (Milestones 2–4).
