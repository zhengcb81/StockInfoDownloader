"""Compatibility import for the owned adapters.stock interface."""

from .stockinfo_dl.adapters.stock import (
    STOCK_NAME_API_TEMPLATE,
    get_stock_name,
    log,
    standardize_stock_code,
)
__all__ = [
    "STOCK_NAME_API_TEMPLATE",
    "get_stock_name",
    "log",
    "standardize_stock_code",
]

