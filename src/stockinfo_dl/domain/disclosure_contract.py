"""Published isolated CNINFO request, candidate, and staged receipt values."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
import re
from typing import Any

ADAPTER_NAME = "stockinfo-cninfo"
ADAPTER_VERSION = "1.3.0"
SCHEMA_VERSION = "1.0"

MODE_EXACT = "exact"
MODE_LATEST_AS_OF = "latest_as_of"
_SUPPORTED_MODES = (MODE_EXACT, MODE_LATEST_AS_OF)
_PERIODIC_DOCUMENT_KINDS = frozenset(
    {"annual_report", "semi_annual_report", "quarterly_report"}
)
_COMPACT_DATE_RE = re.compile(r"\d{8}")


def normalize_iso_date(value: Any, *, field_name: str = "as_of_date") -> str:
    """Return one calendar date as ``YYYY-MM-DD``.

    The historical wire form is the ISO date, but callers also send the compact
    ``YYYYMMDD`` form; both name the same day, so the compact form is
    normalized instead of rejected (SID-G08).  Anything that is not a real
    calendar date in either form still raises.
    """
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be text")
    text = value.strip()
    if _COMPACT_DATE_RE.fullmatch(text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(
            f"{field_name} must be an ISO calendar date (YYYY-MM-DD or YYYYMMDD)"
        ) from exc
    return parsed.isoformat()


class AdapterError(RuntimeError):
    """Raised when discovery or staged transport violates the adapter contract.

    ``code`` / ``retryable`` are optional typed attributes so the JSON CLI can
    surface the upstream ``CninfoApiError`` identity without parsing message
    text.  They default to ``None`` for transport-level adapter failures, which
    keeps the CLI's historical type-based classification intact.
    """

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable

def _required_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{name} must be non-empty trimmed text")
    return value

def _optional_text(value: Any, name: str) -> str | None:
    if value is None:
        return None
    return _required_text(value, name)

@dataclass(frozen=True)
class AdapterDiscoveryRequest:
    stock_code: str
    stock_name: str
    document_kind: str
    fiscal_year: int | None = None
    org_id: str | None = None
    suffix: str = "periodicReports"
    allowed_keywords: tuple[str, ...] = ()
    # None (default) means "caller did not choose": the adapter applies its
    # own safe default exclusions.  An explicit tuple — including the empty
    # tuple — takes over completely, so passing () deliberately recalls
    # summary announcements (SID-G02).
    excluded_keywords: tuple[str, ...] | None = None
    # None (default) reads the whole window; a positive integer caps the page
    # walk and stops with the records read so far (SID-G03).
    max_pages: int | None = None
    # Trailing optional fields added by G4-SID-LATEST.  Everything above keeps
    # its original position so every historical exact-mode call still works.
    mode: str | None = MODE_EXACT
    as_of_date: str | None = None
    fiscal_period: str | None = None
    form_type: str | None = None
    discovery_since_date: str | None = None
    provider_document_id: str | None = None

    def __post_init__(self) -> None:
        for name in ("stock_code", "stock_name", "document_kind", "suffix"):
            object.__setattr__(self, name, _required_text(getattr(self, name), name))
        object.__setattr__(self, "org_id", _optional_text(self.org_id, "org_id"))
        object.__setattr__(
            self,
            "provider_document_id",
            _optional_text(self.provider_document_id, "provider_document_id"),
        )
        object.__setattr__(self, "document_kind", self.document_kind.lower())

        mode = "exact" if self.mode is None else self.mode
        if not isinstance(mode, str):
            raise TypeError("mode must be text")
        mode = mode.strip().lower()
        if mode not in _SUPPORTED_MODES:
            raise ValueError(f"mode must be one of {_SUPPORTED_MODES}: {self.mode!r}")
        object.__setattr__(self, "mode", mode)

        as_of = self.as_of_date
        if as_of is not None:
            # ``YYYYMMDD`` is the same day as the ISO form and is normalized
            # rather than rejected (SID-G08).
            object.__setattr__(self, "as_of_date", normalize_iso_date(as_of))

        since = self.discovery_since_date
        if since is not None:
            normalized_since = normalize_iso_date(
                since, field_name="discovery_since_date"
            )
            object.__setattr__(self, "discovery_since_date", normalized_since)
            if self.as_of_date is not None and normalized_since > self.as_of_date:
                raise ValueError(
                    "discovery_since_date must not be after as_of_date"
                )

        if mode == MODE_LATEST_AS_OF:
            if self.as_of_date is None:
                raise ValueError("as_of_date is required when mode is latest_as_of")
            # Every document kind may be read as-of a date: the latest window
            # plus the title/period filters decide what is visible, so a
            # non-periodic kind (e.g. a prospectus) is no longer rejected here
            # (SID-G08).

        if self.fiscal_year is None:
            if mode == MODE_EXACT and self.document_kind != "prospectus":
                raise ValueError("fiscal_year is required when mode is exact")
        else:
            if isinstance(self.fiscal_year, bool) or not isinstance(
                self.fiscal_year, int
            ):
                raise TypeError("fiscal_year must be an integer")
            if not 1990 <= self.fiscal_year <= 2200:
                raise ValueError("fiscal_year is outside the supported range")

        if self.max_pages is not None:
            if (
                isinstance(self.max_pages, bool)
                or not isinstance(self.max_pages, int)
                or self.max_pages <= 0
            ):
                raise ValueError("max_pages must be None or a positive integer")
        for name in ("allowed_keywords",):
            value = getattr(self, name)
            if not isinstance(value, tuple) or not all(
                isinstance(item, str) and item.strip() for item in value
            ):
                raise TypeError(f"{name} must be a tuple of non-empty strings")
        excluded = self.excluded_keywords
        if excluded is not None:
            if not isinstance(excluded, tuple) or not all(
                isinstance(item, str) and item.strip() for item in excluded
            ):
                raise TypeError(
                    "excluded_keywords must be None or a tuple of non-empty strings"
                )

        period = _optional_text(self.fiscal_period, "fiscal_period")
        # ``DisclosureCandidate.fiscal_period`` is upper-case (FY/H1/Q1/Q3).
        object.__setattr__(self, "fiscal_period", period.upper() if period else None)
        form = _optional_text(self.form_type, "form_type")
        object.__setattr__(self, "form_type", form.lower() if form else None)

@dataclass(frozen=True)
class DisclosureCandidate:
    candidate_id: str
    provider: str
    provider_document_id: str
    identity_method: str
    market: str
    entity: str
    title: str
    source_url: str
    document_kind: str
    form_type: str
    filing_date: str
    fiscal_year: int | None
    fiscal_period: str | None
    language: str
    amended: bool
    # CW-2.27F / Phase 5: transport_url is the official PDF download URL on
    # ``static.cninfo.com.cn``. It is intentionally NOT a ``source_url``
    # candidate — ``source_url`` is always the human-openable detail page so
    # the catalog record preserves the legitimate provenance URL. The CLI
    # carries transport_url inside the opaque adapter_payload_json so company
    # wiki never mislabels transport URL as the source of truth.
    transport_url: str = ""
    security_id: str | None = None

    def __post_init__(self) -> None:
        kind = self.document_kind.lower() if isinstance(self.document_kind, str) else ""
        if kind in _PERIODIC_DOCUMENT_KINDS:
            if isinstance(self.fiscal_year, bool) or not isinstance(self.fiscal_year, int):
                raise ValueError(
                    f"fiscal_year must be an integer for {self.document_kind!r}"
                )
        elif self.fiscal_year is not None and (
            isinstance(self.fiscal_year, bool) or not isinstance(self.fiscal_year, int)
        ):
            raise TypeError("fiscal_year must be an integer or None")
        if self.fiscal_period is not None and not isinstance(self.fiscal_period, str):
            raise TypeError("fiscal_period must be text or None")

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        if self.security_id is None:
            value.pop("security_id")
        return value

@dataclass(frozen=True)
class StagedDownloadReceipt:
    candidate_id: str
    provider: str
    provider_document_id: str
    source_url: str
    staged_path: str
    content_sha256: str
    byte_size: int
    mime_type: str
    retrieved_at: str
    http_status: int
    adapter_name: str
    adapter_version: str
    etag: str | None = None
    last_modified: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
