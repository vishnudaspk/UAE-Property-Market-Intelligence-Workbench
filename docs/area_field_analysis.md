# Area Field Analysis — `PROCEDURE_AREA` vs `ACTUAL_AREA` (Milestone 1.3)

> **Scope:** Descriptive evidence from the 6-month DLD Transactions CSV (`n = 102,738` rows, `2026-06-08` to `2026-12-07`). No field-selection decision is made here; monetary metrics remain blocked while the procedure mapping is not explicitly approved.

## 1. Overall Agreement Summary
- **Equal** (`|PROCEDURE_AREA - ACTUAL_AREA| <= 1e-6`): **99,116** rows (`96.47%`)
- **Differ** (`both > 0` and unequal): **3,620** rows (`3.52%`)
- **Missing / non-positive:** **2** rows (`0.002%`; `PROCEDURE_AREA` empty, `ACTUAL_AREA` positive)
- **Extreme ratio (`max/min > 5.0`):** **568** rows (flagged in `review_extreme_area_ratios`, never deleted)

## 2. Breakdown of the 3,620 Mismatches

### By `GROUP_EN`
| `GROUP_EN` | Mismatch Count | Share of 3,620 Mismatches | Rate Within Group |
|---|---:|---:|---:|
| `Sales` | 2,366 | 65.36% | 3.30% (of 71,799) |
| `Gifts` | 1,105 | 30.52% | 20.24% (of 5,460) |
| `Mortgage` | 149 | 4.12% | 0.58% (of 25,479) |

Although `Sales` accounts for `65.36%` of all mismatches by volume, `Gifts` has a much higher mismatch rate (`20.24%` vs `3.30%` for `Sales`).

### By `PROP_TYPE_EN`
| `PROP_TYPE_EN` | Mismatch Count | Share of 3,620 Mismatches | Rate Within Property Type |
|---|---:|---:|---:|
| `Unit` | 2,637 | 72.85% | 3.25% (of 81,190) |
| `Land` | 779 | 21.52% | 5.84% (of 13,342) |
| `Building` | 204 | 5.64% | 2.49% (of 8,206) |

### Top Procedures Among Mismatches (`PROCEDURE_EN`)
| `PROCEDURE_EN` | Mismatch Count |
|---|---:|
| `Sell - Pre registration` | 1,500 |
| `Grant` | 842 |
| `Sale` | 742 |
| `Grant Pre-Registration` | 189 |
| `Mortgage Pre-Registration` | 120 |
| `Delayed Sell` | 92 |
| `Grant on Delayed Sell` | 63 |
| `Sell Development` | 25 |
| `Mortgage Registration` | 21 |
| `Grant Development` | 11 |

## 3. Distribution of `PROCEDURE_AREA / ACTUAL_AREA`
- `PROCEDURE_AREA < ACTUAL_AREA`: **2,768** rows (`76.46%` of mismatches)
- `PROCEDURE_AREA > ACTUAL_AREA`: **852** rows (`23.54%` of mismatches)
- Quantiles of `PROCEDURE_AREA / ACTUAL_AREA`:
  - `min`: `0.0013`
  - `5th`: `0.1000`
  - `25th`: `0.4999`
  - `50th (median)`: `0.7499`
  - `75th`: `0.9999`
  - `95th`: `1.0103`
  - `max`: `39.1606`

Notice the sharp clustering at exact fractions (`0.50` = half-share, `0.75` = three-quarter share, `0.10` = tenth-share), alongside small differences near `1.0` (e.g. balcony/common-area adjustments).

## 4. Single-Property Sales Peer Consistency (`PROJECT_EN` + Month + `PROP_TYPE_EN`)
Among single-property `Sales` with a populated `PROJECT_EN` and an area mismatch (`n = 1,813` rows), we examined peer groups `(PROJECT_EN, month, PROP_TYPE_EN)` having at least `5` single-property sales and at least `1` area mismatch (**204** peer groups):
- **Median coefficient of variation (CV = std / mean) of `TRANS_VALUE / PROCEDURE_AREA`:** `0.1278`
- **Median CV of `TRANS_VALUE / ACTUAL_AREA`:** `0.1859`
- **Lower CV (more consistent with peers):** `PROCEDURE_AREA` won in **150 / 204** peer groups (`73.5%`); `ACTUAL_AREA` won in **54 / 204** (`26.5%`).

## 5. What the Data Suggests vs What Remains Unverified
- **What the data suggests:** In many mismatches—especially `Gifts` (`Grant`) and fractional transfers—`PROCEDURE_AREA` appears to reflect the transacted/granted fractional share (e.g., `50%` or `10%` of the property) while `ACTUAL_AREA` reflects the full underlying property area, which would explain why `TRANS_VALUE / PROCEDURE_AREA` is more consistent with project-month peers in `73.5%` of tested groups. Conversely, in ~`23.5%` of mismatches `PROCEDURE_AREA > ACTUAL_AREA` (up to `39x`), which is not explained by fractional ownership alone.
- **What remains unverified:** Official DLD definitions of `PROCEDURE_AREA` vs `ACTUAL_AREA` (e.g., net vs gross, BUA vs plot, transacted share vs unit area) have not been confirmed from DLD documentation. Once the procedure mapping is explicitly approved, `price_per_sqft` can be computed only when `PROCEDURE_AREA` and `ACTUAL_AREA` agree (`equal`).
