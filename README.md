# Royal Haven LLC — UAE Property Market Intelligence Workbench (MVP)

Internal, evidence-backed market research and decision-support workbench for a UAE off-plan real-estate advisor.

> **Scope & Compliance:** This is **not** a lead-scraping tool. It does not collect, infer, or export owner/investor personal contact data, and does not scrape Bayut, Property Finder, or CAPTCHA-protected portals.

## Milestone 1 Foundation Capabilities
- **Source Registry (`config/sources.yaml`)**: Legal/permission gate enforcing source metadata and `personal_data_allowed: false` before ingestion.
- **Two-Level Data Model (`transaction_events` + `transaction_properties`)**: Preserves every property-level row without collapsing or dropping multi-property events (such as portfolio mortgages), while separating event-level counts (`sale_events`) from property-level counts (`sale_property_records`).
- **Fingerprint Idempotency (`row_fingerprint`, `occurrence_index`)**: Hashes the 22 mapped DLD source fields in canonical order; preserves identical duplicate rows; skips identical file re-imports; and adds only excess occurrences on overlapping imports. Filename, file hash, and source row number remain separate provenance.
- **Event Identity and Reviews**: Event identity is `TRANSACTION_NUMBER + GROUP_EN + PROCEDURE_EN`; date disagreements within an event and procedure disagreements at the broader candidate-event level appear in `review_event_inconsistent`. Cross-group Lease-to-Own Sales/Mortgage links appear separately in `review_linked_cross_group_events` as informational relationships.
- **Non-Destructive Review Tables**: Flags `review_possible_revisions`, `review_extreme_area_ratios` (`>5x`), and `review_coverage_diff` without auto-overwriting or deleting rows.
- **Monetary Metric Approval Gate**: `price_per_sqft` and `event_value_aed` remain `NULL` until `config/procedure_mapping.yaml` has an explicit `APPROVED` status. Property-level `TRANS_VALUE` values remain preserved; repeated values are never summed or multiplied, and differing values are not interpreted as allocations.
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

# Compare an incoming CSV to the warehouse without writing
uv run rh-intel overlap-check path\to\new_export.csv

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

## Known Limitations
- Event identity uses `TRANSACTION_NUMBER|GROUP_EN|PROCEDURE_EN`; instance dates are reviewed for disagreements rather than used as identity. `config/procedure_mapping.yaml` remains `UNVERIFIED` pending official DLD definitions.
- Event-level values and AED/sqft remain blocked while the procedure mapping is not explicitly approved. For multi-property events, `event_value_aed` is always `NULL` (`unknown_multi_property`); repeated or differing property-level `TRANS_VALUE` values are preserved as supplied.
- No ADREC, rent, project snapshot, or Streamlit dashboard modules yet (Milestones 2–4).
