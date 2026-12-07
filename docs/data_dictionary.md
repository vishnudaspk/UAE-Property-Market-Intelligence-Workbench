# DLD Transactions Data Dictionary (Milestone 1.2)

> **Validation Scope:** Profiled against the 6-month DLD Transactions CSV (`n = 102,738` rows, 22 columns, `2026-06-08` to `2026-12-07`, UTF-8 with BOM `utf-8-sig`, comma-delimited).
> **Record Identity:** DLD supplies no stable property-line ID in these 22 columns. Row identity is `(row_fingerprint, occurrence_index)`. The candidate event key `TRANSACTION_NUMBER + "|" + GROUP_EN + "|" + PROCEDURE_EN + "|" + INSTANCE_DATE` is **UNVALIDATED** across multi-file history.

| Source Column | Canonical Field | Meaning | Sample Null/Empty Rate (n=102,738) | How Used |
|---|---|---|---|---|
| `TRANSACTION_NUMBER` | `source_transaction_id` | DLD transaction reference number (not unique; repeats across `Lease to Own` `Sales`/`Mortgage` pairs and multi-property portfolio events) | 0.00% | Preserved verbatim; part of `event_key` |
| `INSTANCE_DATE` | `transaction_datetime`, `transaction_date` | Registration/instance timestamp (`YYYY-MM-DD HH:MM:SS`); **timezone unknown/local** | 0.00% | Parsed to `transaction_datetime` and `transaction_date` |
| `GROUP_EN` | `transaction_type_raw`, `transaction_class` | Transaction group (`Sales`, `Mortgage`, `Gifts`) | 0.00% | Mapped to `sale` / `mortgage` / `gift` / `unknown` |
| `PROCEDURE_EN` | `procedure_type_raw` | Specific DLD procedure label (`36` distinct values observed) | 0.00% | Preserved raw; proposed grouping in `config/procedure_mapping.yaml` (`UNVERIFIED`, unused in metrics) |
| `IS_OFFPLAN_EN` | `development_status_raw`, `development_status` | Official off-plan indicator (`Ready`, `Off-Plan`) | 0.00% | Mapped via `development_status_map` (`ready` / `off_plan` / `unknown`) |
| `IS_FREE_HOLD_EN` | `ownership_type_raw` | Freehold indicator (`Free Hold`, `Non Free Hold`) | 0.00% | Preserved raw |
| `USAGE_EN` | `usage_raw` | Property usage (unverified; empty in all 102,738 rows) | 100.00% | Preserved raw only; unused |
| `AREA_EN` | `area_name` | Community/area name | 0.00% | Required; area grouping |
| `PROP_TYPE_EN` | `property_type_raw` | Top-level property type (`Unit`, `Land`, `Building`) | 0.00% | Required; explicit filter enforced for AED/sqft metrics |
| `PROP_SB_TYPE_EN` | `property_sub_type_raw` | Property sub-type (unverified full domain) | 1.59% | Preserved raw |
| `TRANS_VALUE` | `transaction_value_aed` | Registered value in AED (positive required; repeated across rows in multi-property events) | 0.00% | Sales-only for price/value metrics; `event_value_aed = NULL` on multi-property events |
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
- **`transaction_events`**: One row per `event_key` (`property_record_count`, `multi_property_event`, `event_value_aed` = `NULL` when `multi_property_event = TRUE`).
- **`transaction_properties`**: One row per source row, keyed by `(row_fingerprint, occurrence_index)`. `price_per_sqft` is computed **only** when `transaction_class == 'sale'` AND `property_record_count == 1` AND `area_agreement_flag == 'equal'`.
- **Review tables (flag only, never auto-overwrite/delete):** `review_event_inconsistent`, `review_possible_revisions`, `review_extreme_area_ratios`, `review_coverage_diff`.
