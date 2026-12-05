"""Legacy batch command entry for existing SID checkout consumers."""

from src.stockinfo_dl.cli.batch_cli import UnifiedRunner, get_real_stock_name, main
from src.stockinfo_dl.cli.work_plan import WorkPlan, plan_work

# Existing checkout consumers import these names from the legacy entry, so they
# are a declared public surface rather than unused imports.
__all__ = ["UnifiedRunner", "WorkPlan", "get_real_stock_name", "main", "plan_work"]

if __name__ == "__main__":
    raise SystemExit(main())
