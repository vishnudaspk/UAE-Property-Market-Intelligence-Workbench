"""Vectorised unit conversions, area agreement checks, and price/sqft rules."""

from __future__ import annotations

import numpy as np
import pandas as pd

SQM_TO_SQFT: float = 10.7639104167


def sqm_to_sqft(area_sqm: float) -> float:
    """Convert square meters to square feet using the exact factor 10.7639104167."""
    if area_sqm <= 0:
        raise ValueError(f"Area in sqm must be positive, got {area_sqm}")
    return area_sqm * SQM_TO_SQFT


def evaluate_area_and_price_vectorised(
    transaction_value_aed: pd.Series,
    transaction_class: pd.Series,
    event_property_count: pd.Series,
    procedure_area_sqm: pd.Series,
    actual_area_sqm: pd.Series,
    extreme_ratio_threshold: float = 5.0,
    procedure_mapping_approved: bool = False,
) -> pd.DataFrame:
    """Evaluate area agreement, extreme ratios, and price_per_sqft vectorised.

    price_per_sqft is computed ONLY when:
      1. transaction_class == "sale"
      2. event_property_count == 1
      3. procedure_area_sqm and actual_area_sqm are both positive and equal (within 1e-6).
      4. procedure_mapping.yaml has an explicit APPROVED status.
    """
    proc_pos = procedure_area_sqm.notna() & (procedure_area_sqm > 0)
    act_pos = actual_area_sqm.notna() & (actual_area_sqm > 0)
    both_pos = proc_pos & act_pos

    equal_mask = both_pos & ((procedure_area_sqm - actual_area_sqm).abs() <= 1e-6)
    differ_mask = both_pos & (~equal_mask)

    area_agreement = np.where(
        ~both_pos,
        "missing",
        np.where(equal_mask, "equal", "differ"),
    )

    area_ratio = pd.Series(np.nan, index=transaction_value_aed.index, dtype="float64")
    if both_pos.any():
        smaller = np.minimum(procedure_area_sqm[both_pos], actual_area_sqm[both_pos])
        larger = np.maximum(procedure_area_sqm[both_pos], actual_area_sqm[both_pos])
        area_ratio.loc[both_pos] = larger / smaller

    review_flag = pd.Series(None, index=transaction_value_aed.index, dtype="object")
    review_flag.loc[area_ratio > extreme_ratio_threshold] = "extreme_area_ratio"

    is_sale = transaction_class == "sale"
    is_single = event_property_count == 1
    eligible = is_sale & is_single & equal_mask & procedure_mapping_approved

    price_per_sqft = pd.Series(np.nan, index=transaction_value_aed.index, dtype="float64")
    price_per_sqft.loc[eligible] = transaction_value_aed.loc[eligible] / (
        procedure_area_sqm.loc[eligible] * SQM_TO_SQFT
    )

    reason = pd.Series(None, index=transaction_value_aed.index, dtype="object")
    reason.loc[~is_sale] = "not_a_sale"
    reason.loc[~is_single] = "multi_property_event"
    reason.loc[differ_mask] = "area_fields_differ"
    reason.loc[~both_pos] = "missing_area"
    if not procedure_mapping_approved:
        otherwise_eligible = is_sale & is_single & equal_mask
        reason.loc[otherwise_eligible] = "procedure_mapping_unapproved"

    return pd.DataFrame(
        {
            "area_agreement_flag": pd.Series(area_agreement, index=transaction_value_aed.index),
            "area_ratio": area_ratio,
            "review_flag": review_flag,
            "price_per_sqft": price_per_sqft,
            "price_per_sqft_reason": reason,
        }
    )
