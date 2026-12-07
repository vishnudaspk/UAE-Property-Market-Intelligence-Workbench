"""Unit conversions and explicit area-field selection rules."""

from __future__ import annotations

from typing import Literal

SQM_TO_SQFT: float = 10.7639104167


def sqm_to_sqft(area_sqm: float) -> float:
    """Convert square meters to square feet using the exact factor 10.7639104167."""
    if area_sqm <= 0:
        raise ValueError(f"Area in sqm must be positive, got {area_sqm}")
    return area_sqm * SQM_TO_SQFT


def select_chosen_area_sqm(
    transaction_size_sqm: float | None,
    property_size_sqm: float | None,
    chosen_area_field: Literal["transaction_size_sqm", "property_size_sqm"],
) -> float:
    """Select the configured area field without silently substituting the other."""
    if chosen_area_field == "transaction_size_sqm":
        val = transaction_size_sqm
    elif chosen_area_field == "property_size_sqm":
        val = property_size_sqm
    else:
        raise ValueError(f"Unsupported chosen_area_field: {chosen_area_field}")

    if val is None or val <= 0:
        raise ValueError(
            f"Configured chosen_area_field '{chosen_area_field}' is missing or non-positive ({val})"
        )
    return val


def compute_price_per_sqft(amount_aed: float, chosen_area_sqm: float) -> float:
    """Compute AED per sqft from amount_aed and the chosen area in sqm."""
    if amount_aed <= 0:
        raise ValueError(f"amount_aed must be positive, got {amount_aed}")
    area_sqft = sqm_to_sqft(chosen_area_sqm)
    return amount_aed / area_sqft
