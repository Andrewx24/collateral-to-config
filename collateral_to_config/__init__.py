"""collateral-to-config: Turn AR onboarding collateral into validated account configs."""

from collateral_to_config.pipeline import build_config
from collateral_to_config.schema import (
    ALLOWED_TEMPLATE_VARIABLES,
    CANONICAL_AR_FIELDS,
    REQUIRED_AR_FIELDS,
    AccountConfig,
    DataReport,
    DunningStep,
    ReviewItem,
    RowIssue,
    Template,
)

__version__ = "0.1.0"

__all__ = [
    "ALLOWED_TEMPLATE_VARIABLES",
    "CANONICAL_AR_FIELDS",
    "REQUIRED_AR_FIELDS",
    "AccountConfig",
    "DataReport",
    "DunningStep",
    "ReviewItem",
    "RowIssue",
    "Template",
    "__version__",
    "build_config",
]
