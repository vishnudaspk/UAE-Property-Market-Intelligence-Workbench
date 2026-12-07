# DLD Transactions Data Dictionary (Milestone 1.3)

> **Validation Scope:** Profiled against the 6-month DLD Transactions CSV (`n = 102,738` rows, 22 columns, `2026-06-08` to `2026-12-07`, UTF-8 with BOM `utf-8-sig`, comma-delimited).
> **Record Identity:** DLD supplies no stable property-line ID in these 22 columns. Row identity is `(row_fingerprint, occurrence_index)`. Event identity is `TRANSACTION_NUMBER + "|" + GROUP_EN + "|" + PROCEDURE_EN`; dates are validated within that identity.

| Source Column | Canonical Field | Meaning | Sample Null/Empty Rate (n=102,738) | How Used |
|---|---|---|---|---|
| `TRANSACTION_NUMBER` | `source_transaction_id` | DLD transaction reference number (not unique; repeats across `Lease to Own` `Sales`/`Mortgage` pairs and multi-property portfolio events) | 0.00% | Preserved verbatim; part of `event_key` |
| `INSTANCE_DATE` | `transaction_datetime`, `transaction_date` | Registration/instance timestamp (`YYYY-MM-DD HH:MM:SS`); **timezone unknown/local** | 0.00% | Parsed to `transaction_datetime` and `transaction_date` |
| `GROUP_EN` | `transaction_type_raw`, `transaction_class` | Transaction group (`Sales`, `Mortgage`, `Gifts`) | 0.00% | Mapped to `sale` / `mortgage` / `gift` / `unknown` |
| `PROCEDURE_EN` | `procedure_type_raw` | Specific DLD procedure label (`36` distinct values observed) | 0.00% | Preserved raw; proposed grouping in `config/procedure_mapping.yaml` (`UNVERIFIED`; monetary outputs remain gated until explicitly `APPROVED`) |
| `IS_OFFPLAN_EN` | `development_status_raw`, `development_status` | Official off-plan indicator (`Ready`, `Off-Plan`) | 0.00% | Mapped via `development_status_map` (`ready` / `off_plan` / `unknown`) |
| `IS_FREE_HOLD_EN` | `ownership_type_raw` | Freehold indicator (`Free Hold`, `Non Free Hold`) | 0.00% | Preserved raw |
| `USAGE_EN` | `usage_raw` | Property usage (unverified; empty in all 102,738 rows) | 100.00% | Preserved raw only; unused |
| `AREA_EN` | `area_name` | Community/area name | 0.00% | Required; area grouping |
| `PROP_TYPE_EN` | `property_type_raw` | Top-level property type (`Unit`, `Land`, `Building`) | 0.00% | Required; explicit filter enforced for AED/sqft metrics |
| `PROP_SB_TYPE_EN` | `property_sub_type_raw` | Property sub-type (unverified full domain) | 1.59% | Preserved raw |
| `TRANS_VALUE` | `transaction_value_aed` | Registered value in AED (positive required; repeated or differing values across property rows are retained exactly) | 0.00% | Preserved on every property row; never summed or multiplied across properties |
| `PROCEDURE_AREA` | `procedure_area_sqm` | Area in sqm associated with procedure (unverified vs `ACTUAL_AREA`; see `docs/area_field_analysis.md`) | 0.002% (2 rows) | Kept separate; never substituted for `actual_area_sqm` |
| `ACTUAL_AREA` | `actual_area_sqm` | Actual area in sqm (unverified vs `PROCEDURE_AREA`) | 0.00% | Kept separate; never substituted for `procedure_area_sqm` |
| `ROOMS_EN` | `rooms_raw` | Room/bedroom label (`1 B/R`, `Studio`, `2 B/R`, `NA`, etc.) | 12.99% | Preserved raw |
| `PARKING` | `parking_raw` | Parking text (mixed alphanumeric e.g. `1`, `EU`, `B1-13, B1-14`) | 22.93% | Preserved as text only, never numeric |
| `NEAREST_METRO_EN` | `nearest_metro` | Nearest metro station name | 50.71% | Preserved raw |
| `NEAREST_MALL_EN` | `nearest_mall` | Nearest mall name | 51.64% | Preserved raw |
| `NEAREST_LANDMARK_EN` | `nearest_landmark` | Nearest landmark name | 37.98% | Preserved raw |
| `TOTAL_BUYER` | `total_buyer_raw` | Buyer count field (unverified; `'0'` in all 102,738 rows) | 0.00% | Preserved raw only; unused |
| `TOTAL_SELLER` | `total_seller_raw` | Seller count field (unverified; `'0'` in all 102,738 rows) | 0.00% | Preserved raw only; unused |
| `MASTER_PROJECT_EN` | `master_project_name` | Master development name | 99.63% | Preserved raw (separate from `project_name`) |
| `PROJECT_EN` | `project_name` | Specific project name | 13.01% | Preserved raw (separate from `master_project_name`) |

## Warehouse Tables (Two-Level Model)
- **Event identity**: `TRANSACTION_NUMBER + GROUP_EN + PROCEDURE_EN` (`source_transaction_id|transaction_type_raw|procedure_type_raw`). `INSTANCE_DATE` is not part of the key; date disagreements within that event are reviewed.
- **`transaction_events`**: One row per event identity with `property_record_count` and `multi_property_event`. `event_value_aed` remains `NULL` for multi-property events and while `procedure_mapping.yaml` is not explicitly approved.
- **`transaction_properties`**: One row per source row, keyed by `(row_fingerprint, occurrence_index)`. The fingerprint uses all 22 mapped source fields in canonical order. Identical rows get occurrence indexes 1, 2, 3, etc. Filename, SHA-256 file hash, and original row number are separate provenance columns.
- **`price_per_sqft`**: Remains `NULL` with `procedure_mapping_unapproved` unless procedure mapping status is explicitly `APPROVED`; once approved, it additionally requires a single-property sale and equal positive area fields.
- **`review_linked_cross_group_events`**: Informational pairs for the same transaction number and Lease-to-Own procedure represented under both Sales and Mortgage. This is not an error classification.
- **`review_event_inconsistent`**: Genuine inconsistencies only: differing dates within an event identity, or differing procedures within the broader transaction-number + group candidate event.
- **Other review tables (flag only, never auto-overwrite/delete):** `review_possible_revisions`, `review_extreme_area_ratios`, `review_coverage_diff`.
