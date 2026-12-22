"""Basic package smoke tests."""

import collateral_to_config


def test_package_version() -> None:
    assert collateral_to_config.__version__ == "0.1.0"
