"""Pure CNINFO report metadata domain.

Both the announcement API reader and the company-wiki adapter need to turn an
official announcement title into a document kind / fiscal year / form type /
period / amendment flag.  That is a pure string decision: it must not depend on
the adapter, the downloader, the browser or Playwright.

This module is the single owner of that decision.  ``src.cninfo_api`` (lower
layer) and ``src.company_wiki_adapter`` (upper layer) both import *down* into
it, so the dependency direction stays API → domain ← adapter.
"""

from __future__ import annotations

import re

__all__ = ["report_metadata"]

# Read an explicitly stated fiscal year, including archival announcements.
_YEAR_RE = re.compile(r"(?<!\d)(\d{4})(?=年)")
_QUARTER_RE = re.compile(r"(?:第)?([一二三四1234])(?:季度报告|季报)")
_QUARTER_NUMBERS = dict(zip("一二三四1234", "12341234"))

_AMENDED_TOKENS = ("修订", "更正", "更新后", "修正版")


def report_metadata(title: str) -> tuple[str, int | None, str, str, bool]:
    """Classify an announcement title.

    Returns ``(document_kind, fiscal_year, form_type, fiscal_period, amended)``.

    ``document_kind`` is one of ``annual_report`` / ``semi_annual_report`` /
    ``quarterly_report`` / ``other``; ``fiscal_year`` is ``None`` when the title
    does not state one (callers must never invent it); ``fiscal_period`` is
    ``FY`` / ``H1`` / ``Q1`` through ``Q4`` / ``UNKNOWN``.
    """
    compact = "".join(title.split())
    year_match = _YEAR_RE.search(compact)
    fiscal_year = int(year_match.group(1)) if year_match else None
    amended = any(token in compact for token in _AMENDED_TOKENS)
    if any(token in compact for token in ("半年度报告", "半年报")):
        return "semi_annual_report", fiscal_year, "interim_report", "H1", amended
    quarter = _QUARTER_RE.search(compact)
    if quarter is not None or "季度报告" in compact:
        period = "Q" + _QUARTER_NUMBERS[quarter[1]] if quarter is not None else "UNKNOWN"
        return "quarterly_report", fiscal_year, "quarterly_report", period, amended
    if any(token in compact for token in ("年度报告", "年报")):
        return "annual_report", fiscal_year, "annual_report", "FY", amended
    return "other", fiscal_year, "other", "UNKNOWN", amended
