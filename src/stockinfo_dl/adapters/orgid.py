"""Org ID resolver — fetches org_id from cninfo.com.cn for a given stock code.

Uses the cninfo announcement query API (HTTP POST) for reliable resolution,
fall back to browser-based crawling only when the API fails.
"""
import re
import time
from typing import Any, Optional

from ..domain import constants as C
from ..adapters.browser import PlaywrightBrowser
from ..adapters.cninfo_api import CninfoAnnouncementClient, CninfoApiError
from ..observability.logger import log
from ..domain.string_utils import standardize_stock_code


class OrgIdCrawler:
    """Resolves org_id from cninfo.com.cn via HTTP API, with browser fallback."""

    def __init__(
        self,
        browser_strategy: Optional[Any] = None,
        strategy_type: str = "playwright",
        config: Optional[dict] = None,
        *,
        client: CninfoAnnouncementClient | None = None,
    ):
        self._browser = browser_strategy
        self._owns_browser = browser_strategy is None
        self._client = client if client is not None else CninfoAnnouncementClient()
        self._config = config or {}

    def get_org_id(self, stock_code: str) -> Optional[str]:
        """Get org_id for a stock code. Tries HTTP API first, then browser."""
        code = standardize_stock_code(stock_code)
        if not code:
            log.warning(f"Invalid stock code: {stock_code}")
            return None

        # Strategy 1: HTTP API (fast, reliable, no browser needed)
        try:
            org_id = self._client.resolve_org_id(code)
        except CninfoApiError:
            log.warning("Org ID HTTP lookup failed for %s", code, exc_info=True)
            org_id = None
        if org_id:
            return org_id

        # Strategy 2: Browser-based crawl (fallback)
        log.info(f"API lookup failed for {code}, falling back to browser crawl")
        return self._crawl_via_browser(code)

    def _crawl_via_browser(self, stock_code: str) -> Optional[str]:
        """Fallback: crawl org_id using browser automation."""
        try:
            if self._owns_browser:
                self._browser = PlaywrightBrowser(headless=True, config=self._config)
                self._browser.initialize()

            try:
                return self._crawl(stock_code)
            finally:
                if self._owns_browser and self._browser:
                    self._browser.close()
        except Exception:
            log.error("Org ID browser crawl failed", exc_info=True)
        return None

    def _crawl(self, stock_code: str) -> Optional[str]:
        """Core crawl logic — search → find company link → extract org_id."""
        browser = self._browser
        if browser is None:
            return None
        search_url = C.SEARCH_URL_TEMPLATE.format(stock_code=stock_code)
        log.info(f"Searching for org_id: {search_url}")

        if not browser.navigate(search_url):
            log.error("Failed to navigate to search page")
            return None

        time.sleep(C.SPA_CONTENT_WAIT)

        # Find company link using XPath selector
        elements = browser.find_elements(
            f"xpath=//a[contains(@href, 'new/disclosure') and contains(@href, '{stock_code}')]"
        )
        for el in elements:
            try:
                href = browser.get_attribute(el, "href") or ""
                if not href:
                    continue

                match = re.search(r"orgId=([^&]+)", href)
                if match:
                    org_id = match.group(1)
                    log.info(f"Found org_id: {stock_code} → {org_id}")
                    return org_id
            except Exception:
                log.debug("Org ID link inspection failed", exc_info=True)
                continue

        # Fallback: extract from page source
        try:
            page_source = browser.get_page_source()
            match = re.search(r"orgId['\"]?\s*[:=]\s*['\"]([^'\"]+)", page_source)
            if match:
                org_id = match.group(1)
                log.info(f"Found org_id from page source: {stock_code} → {org_id}")
                return org_id
        except Exception:
            log.debug("Org ID page source inspection failed", exc_info=True)

        log.warning(f"Could not find org_id for {stock_code}")
        return None
