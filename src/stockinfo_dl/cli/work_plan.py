"""Resolve one ordinary batch launch to the source of its work."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import load_companies


@dataclass
class WorkPlan:
    """What one launch was asked to run, and where the ask came from."""

    source: str  # cli-stock | companies-file | test-cases | config-companies | config-stock | none
    stock_code: Optional[str] = None
    companies: Optional[List[Dict[str, Any]]] = None
    test_cases: Optional[List[Dict[str, Any]]] = None
    # Company-list runs resume through the progress tracker under this name.
    progress_name: Optional[str] = None
    reason: str = ""  # source == "none": why nothing was asked

def _specified_items(config: Dict[str, Any], key: str) -> Optional[List[Any]]:
    """The list a caller actually specified, or None for absent/empty."""
    value = config.get(key)
    if isinstance(value, list) and value:
        return value
    return None

def plan_work(
    cli_stock_code: Optional[str],
    companies_path: Optional[str],
    config: Dict[str, Any],
) -> WorkPlan:
    """Decide the input source of one launch, in the documented priority.

        CLI stock_code > --companies file > config.test_cases
        > config.companies > config.stock_code > nothing to run

    A source counts as specified only when it carries at least one item.  The
    empty ``companies``/``test_cases`` lists the config loader injects by
    default -- and an explicitly empty list, indistinguishable after the merge
    -- therefore never shadow a non-empty lower-priority source.

    Only an explicit ``--companies`` path is read here.  An unreadable list
    raises ``ConfigError`` with its native cause on the chain; the caller
    refuses the launch.  An explicit list without entries, or a launch that
    names no item at all, is an empty work list (``source="none"``): that is
    legitimate, never a refusal.
    """
    if cli_stock_code:
        return WorkPlan("cli-stock", stock_code=cli_stock_code)
    if companies_path:
        companies = load_companies(companies_path)
        if not companies:
            name = Path(companies_path).name or companies_path
            return WorkPlan("none", reason=f"companies list {name} has no entries")
        return WorkPlan(
            "companies-file",
            companies=companies,
            progress_name=Path(companies_path).name or companies_path,
        )
    test_cases = _specified_items(config, "test_cases")
    if test_cases is not None:
        return WorkPlan("test-cases", test_cases=test_cases)
    config_companies = _specified_items(config, "companies")
    if config_companies is not None:
        return WorkPlan("config-companies", companies=config_companies, progress_name="config.json")
    if config.get("stock_code"):
        return WorkPlan("config-stock", stock_code=config["stock_code"])
    return WorkPlan(
        "none", reason="no stock code, companies list, test cases or config companies"
    )
