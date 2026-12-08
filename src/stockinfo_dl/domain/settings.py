"""Typed, validated configuration settings and centralized CNINFO endpoints."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any, Mapping
from urllib.parse import urlsplit

from . import constants as C
from .exceptions import ConfigError


def _require_http_url(name: str, value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or any(ch.isspace() for ch in value)
    ):
        raise ConfigError(f"{name} must be a non-empty HTTP(S) URL without whitespace")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ConfigError(f"{name} must be a valid HTTP(S) URL: {value!r}")
    return value


def _require_path(name: str, value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value.startswith("/")
        or any(ch.isspace() for ch in value)
    ):
        raise ConfigError(f"{name} must be a leading-slash URL path without whitespace")
    return value


def _require_host(name: str, value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value
        or "/" in value
        or any(ch.isspace() for ch in value)
    ):
        raise ConfigError(f"{name} must be a valid hostname")
    return value


def _require_host_collection(name: str, value: Any, *, allow_empty: bool = False) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple, set, frozenset)):
        raise ConfigError(f"{name} must be a collection of hostnames")
    hosts = tuple(_require_host(name, item) for item in value)
    if not allow_empty and not hosts:
        raise ConfigError(f"{name} must contain at least one hostname")
    return hosts


def _require_dict_items(name: str, value: Any) -> tuple[dict[str, Any], ...]:
    if not isinstance(value, (list, tuple)):
        raise ConfigError(f"{name} must be a list of objects")
    items: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise ConfigError(f"{name} entries must be JSON objects")
        items.append(dict(item))
    return tuple(items)


@dataclass(frozen=True)
class CninfoEndpoints:
    """Centralized CNINFO hostnames, URLs, and paths."""

    cninfo_host: str = C.CNINFO_HOST
    cninfo_static_host: str = C.CNINFO_STATIC_HOST
    base_url: str = C.BASE_URL
    base_referer_url: str = C.BASE_REFERER_URL
    static_base_url: str = C.STATIC_BASE_URL
    detail_page_path: str = C.DETAIL_PAGE_PATH
    detail_page_base: str = C.DETAIL_PAGE_BASE
    stock_page_base: str = C.STOCK_PAGE_BASE
    announcement_api_url: str = C.ANNOUNCEMENT_API_URL
    stock_directory_url: str = C.STOCK_DIRECTORY_URL
    transport_hosts: frozenset[str] = C.CNINFO_TRANSPORT_HOSTS
    critical_hosts: tuple[str, ...] = C.CNINFO_CRITICAL_HOSTS
    optional_hosts: tuple[str, ...] = C.CNINFO_OPTIONAL_HOSTS

    def __post_init__(self) -> None:
        _require_host("endpoints.cninfo_host", self.cninfo_host)
        _require_host("endpoints.cninfo_static_host", self.cninfo_static_host)
        _require_http_url("endpoints.base_url", self.base_url)
        _require_http_url("endpoints.base_referer_url", self.base_referer_url)
        _require_http_url("endpoints.static_base_url", self.static_base_url)
        _require_path("endpoints.detail_page_path", self.detail_page_path)
        _require_http_url("endpoints.detail_page_base", self.detail_page_base)
        _require_http_url("endpoints.stock_page_base", self.stock_page_base)
        _require_http_url("endpoints.announcement_api_url", self.announcement_api_url)
        _require_http_url("endpoints.stock_directory_url", self.stock_directory_url)
        _require_host_collection("endpoints.transport_hosts", self.transport_hosts)
        _require_host_collection("endpoints.critical_hosts", self.critical_hosts)
        _require_host_collection("endpoints.optional_hosts", self.optional_hosts, allow_empty=True)

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> CninfoEndpoints:
        if not isinstance(raw, Mapping):
            raise ConfigError("endpoints must be a JSON object")
        defaults = cls()
        transport_hosts = (
            frozenset(_require_host_collection("endpoints.transport_hosts", raw["transport_hosts"]))
            if "transport_hosts" in raw
            else defaults.transport_hosts
        )
        critical_hosts = (
            _require_host_collection("endpoints.critical_hosts", raw["critical_hosts"])
            if "critical_hosts" in raw
            else defaults.critical_hosts
        )
        optional_hosts = (
            _require_host_collection(
                "endpoints.optional_hosts", raw["optional_hosts"], allow_empty=True
            )
            if "optional_hosts" in raw
            else defaults.optional_hosts
        )
        return cls(
            cninfo_host=raw.get("cninfo_host", defaults.cninfo_host),
            cninfo_static_host=raw.get("cninfo_static_host", defaults.cninfo_static_host),
            base_url=raw.get("base_url", defaults.base_url),
            base_referer_url=raw.get("base_referer_url", defaults.base_referer_url),
            static_base_url=raw.get("static_base_url", defaults.static_base_url),
            detail_page_path=raw.get("detail_page_path", defaults.detail_page_path),
            detail_page_base=raw.get("detail_page_base", defaults.detail_page_base),
            stock_page_base=raw.get("stock_page_base", defaults.stock_page_base),
            announcement_api_url=raw.get("announcement_api_url", defaults.announcement_api_url),
            stock_directory_url=raw.get("stock_directory_url", defaults.stock_directory_url),
            transport_hosts=transport_hosts,
            critical_hosts=critical_hosts,
            optional_hosts=optional_hosts,
        )


@dataclass(frozen=True)
class DownloadSettings:
    """Active download settings for CNINFO discovery."""

    # Discovery-only optional page cap for the company-wiki CNINFO adapter.
    # ``None`` reads the configured window to the end (SID-G03).
    discovery_max_pages: int | None = None

    def __post_init__(self) -> None:
        if self.discovery_max_pages is not None and (
            isinstance(self.discovery_max_pages, bool)
            or not isinstance(self.discovery_max_pages, int)
            or self.discovery_max_pages <= 0
        ):
            raise ConfigError("download.discovery_max_pages must be None or a positive integer")

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> DownloadSettings:
        if not isinstance(raw, Mapping):
            raise ConfigError("download must be a JSON object")
        return cls(discovery_max_pages=raw.get("discovery_max_pages", None))


@dataclass(frozen=True)
class AntiCrawlerSettings:
    """Active anti-crawler delay range used by Playwright navigation."""

    random_delay_range: tuple[float, float] = C.DEFAULT_DELAY_RANGE

    def __post_init__(self) -> None:
        if len(self.random_delay_range) != 2:
            raise ConfigError("anti_crawler.random_delay_range must contain exactly 2 numbers")
        low, high = self.random_delay_range
        if (
            isinstance(low, bool)
            or isinstance(high, bool)
            or not isinstance(low, (int, float))
            or not isinstance(high, (int, float))
        ):
            raise ConfigError(
                "anti_crawler.random_delay_range must be two finite non-negative numbers with min <= max"
            )
        try:
            finite = math.isfinite(low) and math.isfinite(high)
        except OverflowError as exc:
            raise ConfigError(
                "anti_crawler.random_delay_range must be two finite non-negative numbers with min <= max"
            ) from exc
        if not finite or low < 0 or high < low:
            raise ConfigError(
                "anti_crawler.random_delay_range must be two finite non-negative numbers with min <= max"
            )

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> AntiCrawlerSettings:
        if not isinstance(raw, Mapping):
            raise ConfigError("anti_crawler must be a JSON object")
        if "random_delay_range" not in raw:
            return cls()
        raw_range = raw["random_delay_range"]
        if isinstance(raw_range, (str, bytes)) or not isinstance(raw_range, (list, tuple)):
            raise ConfigError("anti_crawler.random_delay_range must be a 2-element list")
        if len(raw_range) != 2:
            raise ConfigError("anti_crawler.random_delay_range must contain exactly 2 numbers")
        low, high = raw_range[0], raw_range[1]
        if (
            isinstance(low, bool)
            or isinstance(high, bool)
            or not isinstance(low, (int, float))
            or not isinstance(high, (int, float))
        ):
            raise ConfigError("anti_crawler.random_delay_range values must be numbers")
        try:
            bounds = (float(low), float(high))
        except OverflowError as exc:
            raise ConfigError(
                "anti_crawler.random_delay_range values must be finite numbers"
            ) from exc
        return cls(random_delay_range=bounds)


@dataclass(frozen=True)
class LoggingSettings:
    """Active logging configuration."""

    level: str = "INFO"
    log_to_file: bool = True
    log_file: str = f"{C.DEFAULT_LOG_DIR}/downloader.log"

    def __post_init__(self) -> None:
        if not isinstance(self.level, str) or not self.level.strip():
            raise ConfigError("logging.level must be a non-empty string")
        if not isinstance(self.log_to_file, bool):
            raise ConfigError("logging.log_to_file must be a boolean")
        if not isinstance(self.log_file, str):
            raise ConfigError("logging.log_file must be a string")

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> LoggingSettings:
        if not isinstance(raw, Mapping):
            raise ConfigError("logging must be a JSON object")
        defaults = cls()
        return cls(
            level=raw.get("level", defaults.level),
            log_to_file=raw.get("log_to_file", defaults.log_to_file),
            log_file=raw.get("log_file", defaults.log_file),
        )


DEFAULT_ENDPOINTS = CninfoEndpoints()


@dataclass(frozen=True)
class SidSettings:
    """Validated runtime settings for StockInfoDLSimple."""

    save_dir: str = C.DEFAULT_SAVE_DIR
    headless: bool = True
    max_retries: int = 3
    download: DownloadSettings = field(default_factory=DownloadSettings)
    anti_crawler: AntiCrawlerSettings = field(default_factory=AntiCrawlerSettings)
    logging: LoggingSettings = field(default_factory=LoggingSettings)
    endpoints: CninfoEndpoints = DEFAULT_ENDPOINTS
    pages: tuple[dict[str, Any], ...] = ()
    companies: tuple[dict[str, Any], ...] = ()
    test_cases: tuple[dict[str, Any], ...] = ()
    stock_code: str | None = None
    force_crawl_mapping: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.save_dir, str) or not self.save_dir.strip():
            raise ConfigError("save_dir must be a non-empty string")
        if not isinstance(self.headless, bool):
            raise ConfigError("headless must be a boolean")
        if (
            isinstance(self.max_retries, bool)
            or not isinstance(self.max_retries, int)
            or self.max_retries < 0
        ):
            raise ConfigError("max_retries must be a non-negative integer")
        if self.stock_code is not None and (
            not isinstance(self.stock_code, str) or not self.stock_code.strip()
        ):
            raise ConfigError("stock_code must be None or a non-empty string")
        if not isinstance(self.force_crawl_mapping, bool):
            raise ConfigError("force_crawl_mapping must be a boolean")

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> SidSettings:
        """Parse and validate a raw config dict while ignoring unknown legacy keys."""
        if not isinstance(raw, Mapping):
            raise ConfigError("Config file must contain a JSON object")
        defaults = cls()
        download = (
            DownloadSettings.from_mapping(raw["download"])
            if "download" in raw
            else defaults.download
        )
        anti_crawler = (
            AntiCrawlerSettings.from_mapping(raw["anti_crawler"])
            if "anti_crawler" in raw
            else defaults.anti_crawler
        )
        logging_cfg = (
            LoggingSettings.from_mapping(raw["logging"])
            if "logging" in raw
            else defaults.logging
        )
        endpoints = (
            CninfoEndpoints.from_mapping(raw["endpoints"])
            if "endpoints" in raw
            else defaults.endpoints
        )
        pages = _require_dict_items("pages", raw["pages"]) if "pages" in raw else defaults.pages
        companies = (
            _require_dict_items("companies", raw["companies"])
            if "companies" in raw
            else defaults.companies
        )
        test_cases = (
            _require_dict_items("test_cases", raw["test_cases"])
            if "test_cases" in raw
            else defaults.test_cases
        )
        stock_code = raw.get("stock_code", defaults.stock_code)
        if stock_code == "":
            stock_code = None
        return cls(
            save_dir=raw.get("save_dir", defaults.save_dir),
            headless=raw.get("headless", defaults.headless),
            max_retries=raw.get("max_retries", defaults.max_retries),
            download=download,
            anti_crawler=anti_crawler,
            logging=logging_cfg,
            endpoints=endpoints,
            pages=pages,
            companies=companies,
            test_cases=test_cases,
            stock_code=stock_code,
            force_crawl_mapping=raw.get("force_crawl_mapping", defaults.force_crawl_mapping),
        )

    def to_dict(self, *, extras: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Project validated settings to the legacy dict surface without dead defaults.

        When ``extras`` is provided (e.g. a legacy user config file), any unknown
        user-supplied keys are preserved for backward compatibility while active
        keys retain their validated values.
        """
        result: dict[str, Any] = {
            "save_dir": self.save_dir,
            "headless": self.headless,
            "max_retries": self.max_retries,
            "download": {
                "discovery_max_pages": self.download.discovery_max_pages,
            },
            "anti_crawler": {
                "random_delay_range": list(self.anti_crawler.random_delay_range),
            },
            "logging": {
                "level": self.logging.level,
                "log_to_file": self.logging.log_to_file,
                "log_file": self.logging.log_file,
            },
            "pages": [dict(page) for page in self.pages],
            "companies": [dict(company) for company in self.companies],
            "test_cases": [dict(case) for case in self.test_cases],
        }
        if self.stock_code is not None:
            result["stock_code"] = self.stock_code
        if self.force_crawl_mapping:
            result["force_crawl_mapping"] = self.force_crawl_mapping

        if extras is None:
            return result

        for key, value in extras.items():
            if key in ("download", "anti_crawler", "logging") and isinstance(value, Mapping):
                nested = dict(value)
                nested.update(result[key])
                result[key] = nested
            elif key not in result:
                result[key] = value
        return result


__all__ = [
    "AntiCrawlerSettings",
    "CninfoEndpoints",
    "DEFAULT_ENDPOINTS",
    "DownloadSettings",
    "LoggingSettings",
    "SidSettings",
]
