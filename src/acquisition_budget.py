"""Compatibility import for the owned ports.acquisition_budget interface."""

from .stockinfo_dl.ports.acquisition_budget import (
    AcquisitionBudgetExceeded,
    Decimal,
    InvalidOperation,
    ProviderAcquisitionBudget,
)
__all__ = [
    "AcquisitionBudgetExceeded",
    "Decimal",
    "InvalidOperation",
    "ProviderAcquisitionBudget",
]

