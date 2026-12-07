"""Tests for source registry legal/permission gate."""

from pathlib import Path

import pytest

from royal_haven_intel.source_registry import SourcePermissionError, SourceRegistry


def test_source_registry_blocks_pending_and_unregistered() -> None:
    registry = SourceRegistry.from_yaml(Path("config/sources.yaml"))

    active = registry.require_active("synthetic_test_fixture")
    assert active.personal_data_allowed is False
    assert active.status == "active"

    with pytest.raises(SourcePermissionError):
        registry.require_active("adrec_dashboard_manual")

    with pytest.raises(SourcePermissionError):
        registry.require_active("non_existent_source")

    privacy_blocked = SourceRegistry(
        {
            "synthetic_test_fixture": active.model_copy(
                update={"personal_data_allowed": True}
            )
        }
    )
    with pytest.raises(SourcePermissionError, match="personal_data_allowed=true"):
        privacy_blocked.require_active("synthetic_test_fixture")
