"""Tests for vectorised unit conversions, area agreement, and price_per_sqft rules."""

import pandas as pd
import pytest

from royal_haven_intel.config import (
    get_procedure_mapping_status,
    procedure_mapping_is_approved,
)
from royal_haven_intel.transform.units import (
    SQM_TO_SQFT,
    evaluate_area_and_price_vectorised,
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


def test_vectorised_price_per_sqft_all_reason_codes() -> None:
    df = evaluate_area_and_price_vectorised(
        transaction_value_aed=pd.Series(
            [2_152_782.08334, 1_400_000.0, 3_000_000.0, 4_800_000.0, 1_250_000.0]
        ),
        transaction_class=pd.Series(["sale", "mortgage", "sale", "sale", "sale"]),
        event_property_count=pd.Series([1, 1, 2, 1, 1]),
        procedure_area_sqm=pd.Series([100.0, 110.5, 80.0, 20.0, float("nan")]),
        actual_area_sqm=pd.Series([100.0, 110.5, 80.0, 180.0, 68.25]),
        extreme_ratio_threshold=5.0,
        procedure_mapping_approved=True,
    )

    # Row 0: eligible single-property sale with equal areas
    assert df.loc[0, "area_agreement_flag"] == "equal"
    assert df.loc[0, "price_per_sqft"] == pytest.approx(2000.0, rel=1e-6)
    assert pd.isna(df.loc[0, "price_per_sqft_reason"])

    # Row 1: mortgage -> not_a_sale
    assert pd.isna(df.loc[1, "price_per_sqft"])
    assert df.loc[1, "price_per_sqft_reason"] == "not_a_sale"

    # Row 2: multi-property event -> multi_property_event
    assert pd.isna(df.loc[2, "price_per_sqft"])
    assert df.loc[2, "price_per_sqft_reason"] == "multi_property_event"

    # Row 3: area fields differ + extreme ratio
    assert df.loc[3, "area_agreement_flag"] == "differ"
    assert df.loc[3, "review_flag"] == "extreme_area_ratio"
    assert pd.isna(df.loc[3, "price_per_sqft"])
    assert df.loc[3, "price_per_sqft_reason"] == "area_fields_differ"

    # Row 4: missing area -> missing_area
    assert df.loc[4, "area_agreement_flag"] == "missing"
    assert pd.isna(df.loc[4, "price_per_sqft"])
    assert df.loc[4, "price_per_sqft_reason"] == "missing_area"


def test_unapproved_procedure_mapping_blocks_monetary_metrics(tmp_path) -> None:
    config_path = tmp_path / "procedure_mapping.yaml"
    config_path.write_text("status: UNVERIFIED\n", encoding="utf-8")
    assert get_procedure_mapping_status(config_path) == "UNVERIFIED"
    assert not procedure_mapping_is_approved(config_path)

    blocked = evaluate_area_and_price_vectorised(
        transaction_value_aed=pd.Series([1_000_000.0]),
        transaction_class=pd.Series(["sale"]),
        event_property_count=pd.Series([1]),
        procedure_area_sqm=pd.Series([100.0]),
        actual_area_sqm=pd.Series([100.0]),
    )
    assert pd.isna(blocked.loc[0, "price_per_sqft"])
    assert blocked.loc[0, "price_per_sqft_reason"] == "procedure_mapping_unapproved"

    config_path.write_text("status: APPROVED\n", encoding="utf-8")
    assert procedure_mapping_is_approved(config_path)
