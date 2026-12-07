"""Tests for unit conversions and explicit area-field selection."""

import pytest

from royal_haven_intel.transform.units import (
    SQM_TO_SQFT,
    compute_price_per_sqft,
    select_chosen_area_sqm,
    sqm_to_sqft,
)


def test_sqm_to_sqft_exact_factor() -> None:
    assert sqm_to_sqft(1.0) == pytest.approx(SQM_TO_SQFT)
    assert sqm_to_sqft(100.0) == pytest.approx(1076.39104167)


def test_sqm_to_sqft_rejects_non_positive() -> None:
    with pytest.raises(ValueError):
        sqm_to_sqft(0.0)
    with pytest.raises(ValueError):
        sqm_to_sqft(-10.0)


def test_select_chosen_area_does_not_silently_substitute() -> None:
    # When transaction_size_sqm is configured, missing transaction_size_sqm must fail
    # even when property_size_sqm is present.
    with pytest.raises(ValueError):
        select_chosen_area_sqm(
            transaction_size_sqm=None,
            property_size_sqm=120.0,
            chosen_area_field="transaction_size_sqm",
        )

    assert select_chosen_area_sqm(
        transaction_size_sqm=None,
        property_size_sqm=120.0,
        chosen_area_field="property_size_sqm",
    ) == 120.0


def test_compute_price_per_sqft() -> None:
    ppsf = compute_price_per_sqft(amount_aed=2_152_782.08334, chosen_area_sqm=100.0)
    assert ppsf == pytest.approx(2000.0, rel=1e-6)
