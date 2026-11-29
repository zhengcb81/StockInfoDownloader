"""Legacy batch command entry for existing SID checkout consumers."""

from src.stockinfo_dl.cli.batch_cli import UnifiedRunner, get_real_stock_name, main
from src.stockinfo_dl.cli.work_plan import WorkPlan, plan_work

if __name__ == "__main__":
    raise SystemExit(main())
