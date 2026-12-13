"""Pure CNINFO report metadata domain.

Both the announcement API reader and the company-wiki adapter need to turn an
official announcement title into a document kind / fiscal year / form type /
period / amendment flag.  That is a pure string decision: it must not depend on
the adapter, the downloader, the browser or Playwright.

This module is the single owner of that decision.  ``src.cninfo_api`` (lower
layer) and ``src.company_wiki_adapter`` (upper layer) both import *down* into
it, so the dependency direction stays API → domain ← adapter.

A title may omit the fiscal year (``"第一季度报告"``).  The year is then
attributed only from the authoritative category the caller queried *and* the
official announcement date, and only inside that report kind's statutory
disclosure window; otherwise it stays unknown.  ``resolve_report_metadata``
returns the basis next to the five legacy values so callers can audit the
decision instead of trusting a bare number.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date

__all__ = ["ReportMetadata", "report_metadata", "resolve_report_metadata"]

# A title year must be anchored to a report/period marker.  A bare four-digit
# number (announcement serial, price, stock code) is not a fiscal year.
_YEAR_TOKEN = r"(?:19|20)\d{2}"
# Compact Q notation denotes a filing period only before a report word or
# at the end of a title. Reject the Q1 prefix of Q10 and Q3 in an issuer name.
_SHORT_QUARTER = r"[Qq][1-4](?=季度|季报|财报|报告|$)"
_YEAR_RE = re.compile(
    rf"(?<!\d)({_YEAR_TOKEN})(?=年|[一二三四1-4]季|{_SHORT_QUARTER}|半年|中报|中期)"
)
# A period that spans two years ("2024-2025年年度报告") has no single fiscal
# year; taking either end would be a guess.
_REPORT_TOKEN = (
    r"(?:年度报告|年报|半年度报告|半年报|中期报告|中报"
    r"|(?:第)?[一二三四1-4]?(?:季度报告|季报)"
    rf"|{_SHORT_QUARTER})"
)
_YEAR_RANGE_RE = re.compile(
    rf"(?<!\d)({_YEAR_TOKEN})年?\s*[-–—~～至]\s*({_YEAR_TOKEN})"
    rf"(?=年?{_REPORT_TOKEN})"
)
_QUARTER_RE = re.compile(r"(?:第)?([一二三四1234])(?:季度报告|季报)")
_SHORT_QUARTER_RE = re.compile(_SHORT_QUARTER)
_QUARTER_NUMBERS = dict(zip("一二三四1234", "12341234"))

_AMENDED_TOKENS = ("修订", "更正", "更新后", "修正版", "调整后")
_EM_TAG_RE = re.compile(r"</?em>", re.IGNORECASE)
_ISSUER_PREFIX_RE = re.compile(r"^[^:：]{1,30}[:：]")
_TRAILING_PARENS_RE = re.compile(r"(?:[（(][^）()]*[）)])+$")

# ``中报`` must not fire inside "中报告"; 中期报告 is matched separately.
_SEMI_RE = re.compile(r"半年度报告|半年报|中期报告|中报(?!告)")
_ANNUAL_TOKENS = ("年度报告", "年报")
_QUARTER_TOKENS = ("季度报告", "季报")
_PROSPECTUS_TOKEN = "招股说明书"
# Satellite/non-prospectus notices that reference ``招股说明书`` in their title
# (checked after removing ``招股说明书`` itself so ``说明`` inside the core term
# never rejects an actual IPO prospectus).
_PROSPECTUS_SATELLITE_TOKENS = (
    "确认意见",
    "关于刊发",
    "提示性公告",
    "提示公告",
    "附录",
    "摘要",
    "法律意见书",
    "保荐书",
    "反馈意见",
    "问询函",
    "回复",
    "说明",
    "更正公告",
    "补充公告",
    "核查意见",
    "承诺",
    "声明",
    "鉴证",
    "审计报告",
    "审核",
    "意见书",
    "备查",
    "对照表",
    "附件",
    "附表",
    "签署",
    "签字",
    "盖章",
    "专项报告",
    "复核报告",
    "审阅报告",
    "工作报告",
    "保荐报告",
)

# Normalized kind for the official CNINFO category tokens, so a caller may
# pass either the category it queried or the kind it already normalized.
_CATEGORY_KINDS = {
    "category_ndbg_szsh": "annual_report",
    "category_bndbg_szsh": "semi_annual_report",
    "category_yjdbg_szsh": "quarterly_report",
    "category_sjdbg_szsh": "quarterly_report",
    "category_sf_szsh": "prospectus",
}

# (start month/day, end month/day, fiscal-year offset from the filing year)
# inside the statutory disclosure window.  A filing outside the window can be
# a late or amended report from another year, so it proves no unique year.
_DISCLOSURE_WINDOWS: dict[
    tuple[str, str], tuple[tuple[int, int], tuple[int, int], int]
] = {
    ("annual_report", "FY"): ((1, 1), (4, 30), -1),
    ("semi_annual_report", "H1"): ((7, 1), (8, 31), 0),
    ("quarterly_report", "Q1"): ((4, 1), (4, 30), 0),
    ("quarterly_report", "Q3"): ((10, 1), (10, 31), 0),
}


@dataclass(frozen=True)
class ReportMetadata:
    """One title decision plus the basis of any year attribution."""

    document_kind: str
    fiscal_year: int | None
    form_type: str
    fiscal_period: str
    amended: bool
    year_basis: str  # "title" / "category_and_filing_date" / "ambiguous_year_range" / "unknown"
    year_evidence: str | None = None

    def as_tuple(self) -> tuple[str, int | None, str, str, bool]:
        """The legacy five-value shape kept for existing callers."""
        return (
            self.document_kind,
            self.fiscal_year,
            self.form_type,
            self.fiscal_period,
            self.amended,
        )


def report_metadata(
    title: str,
    *,
    category: str | None = None,
    filing_date: str | None = None,
) -> tuple[str, int | None, str, str, bool]:
    """Classify an announcement title.

    Returns ``(document_kind, fiscal_year, form_type, fiscal_period, amended)``.

    ``document_kind`` is one of ``annual_report`` / ``semi_annual_report`` /
    ``quarterly_report`` / ``prospectus`` / ``other``; ``fiscal_year`` is
    ``None`` when the title does not state one and ``category`` +
    ``filing_date`` cannot uniquely attribute it (callers must never invent it);
    ``fiscal_period`` is ``FY`` / ``H1`` / ``Q1`` through ``Q4`` / ``UNKNOWN``.
    """
    return resolve_report_metadata(
        title, category=category, filing_date=filing_date
    ).as_tuple()


def resolve_report_metadata(
    title: str,
    *,
    category: str | None = None,
    filing_date: str | None = None,
) -> ReportMetadata:
    """Classify one title and record where its fiscal year came from.

    ``category`` is the authoritative category the caller queried: either the
    normalized document kind or the official ``category_*`` token.  It is used
    only to attribute a year the title did not state; it never overrides the
    title's own kind or period.  An amended title never falls back: an
    amendment may restate any earlier year, so its filing date alone proves
    nothing.
    """
    compact = _compact(title)
    kind, form_type, period = _classify(compact)
    amended = any(token in compact for token in _AMENDED_TOKENS)
    if kind == "prospectus":
        return ReportMetadata(
            document_kind=kind,
            fiscal_year=None,
            form_type=form_type,
            fiscal_period=period,
            amended=amended,
            year_basis="unknown",
        )
    year_range = _YEAR_RANGE_RE.search(compact)
    if year_range is not None and year_range.group(1) != year_range.group(2):
        return ReportMetadata(
            document_kind=kind,
            fiscal_year=None,
            form_type=form_type,
            fiscal_period=period,
            amended=amended,
            year_basis="ambiguous_year_range",
            year_evidence=(
                f"title_year_range={year_range.group(1)}-{year_range.group(2)}"
            ),
        )
    year_match = _YEAR_RE.search(compact)
    if year_match is not None:
        return ReportMetadata(
            document_kind=kind,
            fiscal_year=int(year_match.group(1)),
            form_type=form_type,
            fiscal_period=period,
            amended=amended,
            year_basis="title",
        )
    # An amendment can restate any earlier year, so the filing date alone
    # proves nothing for it; only an unamended title may be dated by category.
    attributed = None
    if not amended:
        attributed = _attribute_year(kind, period, category, filing_date)
    if attributed is None:
        return ReportMetadata(
            document_kind=kind,
            fiscal_year=None,
            form_type=form_type,
            fiscal_period=period,
            amended=amended,
            year_basis="unknown",
        )
    year, evidence = attributed
    return ReportMetadata(
        document_kind=kind,
        fiscal_year=year,
        form_type=form_type,
        fiscal_period=period,
        amended=amended,
        year_basis="category_and_filing_date",
        year_evidence=evidence,
    )


def _compact(title: str) -> str:
    # Strip CNINFO search-highlight tags (e.g. ``<em>招股</em><em>说明书</em>``)
    # before NFKC + whitespace folding so raw upstream titles classify cleanly.
    cleaned = _EM_TAG_RE.sub("", title)
    # NFKC folds full-width spaces/digits; split() then removes every run of
    # whitespace so ``2024　年`` and ``2024 年`` behave like ``2024年``.
    return "".join(unicodedata.normalize("NFKC", cleaned).split())


def _classify(compact: str) -> tuple[str, str, str]:
    if _is_prospectus(compact):
        return "prospectus", "prospectus", "UNKNOWN"
    if _SEMI_RE.search(compact) is not None:
        return "semi_annual_report", "interim_report", "H1"
    quarter = _QUARTER_RE.search(compact)
    if quarter is not None:
        return "quarterly_report", "quarterly_report", "Q" + _QUARTER_NUMBERS[quarter[1]]
    annual = any(token in compact for token in _ANNUAL_TOKENS)
    abbreviated = _SHORT_QUARTER_RE.search(compact)
    if abbreviated is not None and not annual:
        return "quarterly_report", "quarterly_report", abbreviated[0].upper()
    if any(token in compact for token in _QUARTER_TOKENS):
        return "quarterly_report", "quarterly_report", "UNKNOWN"
    if annual:
        return "annual_report", "annual_report", "FY"
    return "other", "other", "UNKNOWN"


def _is_prospectus(compact: str) -> bool:
    if _PROSPECTUS_TOKEN not in compact:
        return False
    without_issuer = _ISSUER_PREFIX_RE.sub("", compact)
    if compact.startswith("关于") or without_issuer.startswith("关于"):
        return False
    stem = _TRAILING_PARENS_RE.sub("", compact)
    if stem.endswith("公告"):
        return False
    remainder = compact.replace(_PROSPECTUS_TOKEN, "")
    return not any(marker in remainder for marker in _PROSPECTUS_SATELLITE_TOKENS)


def _attribute_year(
    kind: str,
    period: str,
    category: str | None,
    filing_date: str | None,
) -> tuple[int, str] | None:
    if category is None or filing_date is None:
        return None
    if _CATEGORY_KINDS.get(category, category) != kind:
        return None
    window = _DISCLOSURE_WINDOWS.get((kind, period))
    if window is None:
        return None
    filed = _parse_filing_date(filing_date)
    if filed is None:
        return None
    start, end, offset = window
    if not start <= (filed.month, filed.day) <= end:
        return None
    evidence = (
        f"category={category};filing_date={filed.isoformat()};"
        f"window={filed.year:04d}-{start[0]:02d}-{start[1]:02d}"
        f"..{filed.year:04d}-{end[0]:02d}-{end[1]:02d}"
    )
    return filed.year + offset, evidence


def _parse_filing_date(value: str) -> date | None:
    if not isinstance(value, str):
        return None
    text = value.strip().replace("/", "-")
    if re.fullmatch(r"\d{8}", text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None
