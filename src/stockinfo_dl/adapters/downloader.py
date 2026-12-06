"""Core downloader — handles the full download workflow.

This is the heart of the project. ~350 lines doing what the old project needed
29,000 lines for.
"""

import time
from hashlib import sha256
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .download_inventory import subdir_components, verify_downloads
from .download_pages import download_pages, get_links
from ..feedback.download_failure_journal import FailedDownloadLogger
from ..domain import constants as C
from ..adapters.browser import PlaywrightBrowser
from ..domain.disclosure_matching import matches_excluded, matches_keywords
from ..domain.exceptions import BrowserDownloadError, BrowserError, DownloadError, OrgIdError, PaginationError
from ..observability.logger import log
from ..adapters.mapping import MappingManager
from ..domain.models import DownloadRequest, DownloadResult, VerificationIssue, VerificationResult
from ..observability.runtime_steps import checkpoint, exception_types
from ..domain.string_utils import clean_filename
from ..domain.transport_states import LoadState

# Compatibility for existing imports of the downloader's former helpers.
# These are deliberately re-exported (`X as X`) for the legacy module surface.
from threading import Lock as Lock
from ..feedback.feedback_files import atomic_text as atomic_text, exclusive_file as exclusive_file, native_path as native_path
from ..observability.logger import redact as redact


class StockDownloader:
    """Downloads stock documents from cninfo.com.cn."""

    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self.save_dir = config["save_dir"]
        self.max_retries = int(config["max_retries"])
        self.headless = config.get("headless", True)

        # Browser (lazy init)
        self._browser: Optional[PlaywrightBrowser] = None
        self._mapping: Optional[MappingManager] = None

        # E2E test verification fields
        self.skipped_files: List[str] = []
        self.pages_traversed: int = 0
        self.download_count: int = 0
        # Failures observed while serving the *current* request.  The owner
        # must not report success while it already knows a candidate failed.
        self._request_failures: List[Tuple[str, str]] = []

        # Failed download logger
        self._failed_logger = FailedDownloadLogger()

    @property
    def browser(self) -> PlaywrightBrowser:
        if not self._browser:
            self._browser = PlaywrightBrowser(
                headless=self.headless,
                download_dir=self.save_dir,
                config=self.config,
            )
            self._browser.initialize()
        return self._browser

    @property
    def mapping(self) -> MappingManager:
        if not self._mapping:
            self._mapping = MappingManager(
                browser_strategy=self.browser,
                browser_strategy_type="playwright",
            )
        return self._mapping

    # ── Public API ────────────────────────────────────────────────────

    def download(self, request: DownloadRequest) -> DownloadResult:
        """Download documents for a stock. Main entry point."""
        log.info(f"Starting download for {request.stock_code}")
        start = time.time()

        # Reset state
        self.skipped_files = []
        self.pages_traversed = 0
        self._request_failures = []

        try:
            # Resolve org_id
            checkpoint("identity", "resolving", stock_code=request.stock_code)
            if not request.org_id:
                force_crawl = self.config.get("force_crawl_mapping", False)
                request.org_id = self.mapping.get_org_id(
                    request.stock_code, force_refresh=force_crawl
                )
                if not request.org_id:
                    raise OrgIdError(
                        f"Cannot resolve org_id for {request.stock_code}",
                        stock_code=request.stock_code,
                    )

            # Resolve stock name
            if not request.stock_name:
                request.stock_name = (
                    self.mapping.get_stock_name(request.stock_code)
                    or f"Stock_{request.stock_code}"
                )

            checkpoint("identity", "confirmed", stock_code=request.stock_code)
            # Download with retry
            return self._download_with_retry(request, start)

        except Exception as e:
            checkpoint("request", "failed", error_code=type(e).__name__, cause_types=exception_types(e))
            log.error("Download failed for %s", request.stock_code, exc_info=True)
            return DownloadResult(
                success=False,
                errors=[str(e)],
                duration_seconds=time.time() - start,
            )
        finally:
            self._failed_logger.flush()

    def cleanup(self) -> None:
        """Shut down browser."""
        if self._browser:
            self._browser.close()
            self._browser = None

    # ── Download Pipeline ─────────────────────────────────────────────

    def _download_with_retry(
        self, request: DownloadRequest, start_time: float
    ) -> DownloadResult:
        """Retry wrapper around the core download logic."""
        last_result = DownloadResult(success=False)

        for attempt in range(self.max_retries + 1):
            checkpoint("download-attempt", "started", attempt=attempt + 1)
            if attempt > 0:
                log.info(f"Retry attempt {attempt}/{self.max_retries}")
                try:
                    self.browser.restart()
                except Exception:
                    log.debug("Browser restart failed", exc_info=True)

            # Failure bookkeeping is per attempt, matching ``downloaded``.
            # Keeping it per request would let a failed first attempt poison a
            # successful retry and duplicate the same issue.
            self._request_failures = []
            last_result = self._download_internal(request)
            checkpoint("download-attempt", "confirmed" if last_result.success else "failed",
                       attempt=attempt + 1, source_result=last_result.error_code,
                       files_confirmed=last_result.total_files)
            if last_result.success:
                return last_result

            log.warning(f"Attempt {attempt + 1} failed: {last_result.errors}")
            # A typed non-retryable outcome (for example a verification
            # failure) must not re-download the whole company three times.
            if last_result.retryable is False:
                break
            if attempt < self.max_retries:
                # Exponential backoff: 1s, 2s, 4s, ...
                backoff = 2**attempt
                log.info(f"Waiting {backoff}s before retry...")
                time.sleep(backoff)
                # Clear cookies for fresh session
                self.browser.clear_cookies()

        last_result.duration_seconds = time.time() - start_time
        return last_result

    def _download_internal(self, request: DownloadRequest) -> DownloadResult:
        """Core download logic.

        The typed load state is derived per request.  ``request.confirmed_empty``
        is the only way an upstream announcement API can pre-confirm zero
        documents for *this* company and period; nothing is cached on the
        instance, so the next request always re-observes.
        """
        start = time.time()
        downloaded: List[str] = []
        upstream_confirmed_empty = bool(request.confirmed_empty)

        try:
            checkpoint("navigation", "dispatching")
            self._navigate_to_stock_page(request)
            self._wait_for_page_load()
            checkpoint("navigation", "observed")

            if request.suffix:
                has_content = self._switch_tab(request.suffix)
                if not has_content:
                    # The historical code folded this into success/0 files.
                    # Now the typed state decides:
                    #   - CONFIRMED_EMPTY → the announcement API explicitly
                    #     confirmed zero documents for this request.
                    #   - INFRASTRUCTURE_FAIL → no official empty was observed;
                    #     SPA/DNS/resource fault must surface, not be masked.
                    if upstream_confirmed_empty:
                        return DownloadResult(
                            success=True,
                            downloaded_files=[],
                            total_files=0,
                            duration_seconds=time.time() - start,
                            load_state=LoadState.CONFIRMED_EMPTY,
                            error_code=None,
                            retryable=False,
                        )
                    return DownloadResult(
                        success=False,
                        downloaded_files=[],
                        total_files=0,
                        duration_seconds=time.time() - start,
                        load_state=LoadState.INFRASTRUCTURE_FAIL,
                        error_code="upstream_unavailable",
                        retryable=True,
                        errors=[
                            "upstream observed neither official empty nor"
                            " disclosure links after retry"
                        ],
                    )

            self._download_pages(request, downloaded)

            # Post-download verification.  The owner decides the outcome here;
            # callers read ``success`` and never re-judge diagnostics.
            verification = self._verify_downloads(
                request, downloaded, self._request_failures
            )
            if not verification.ok:
                log.warning(
                    f"Post-download verification found {len(verification.issues)}"
                    " blocking issue(s):"
                )
                for issue in verification.issues:
                    log.warning(f"  - [{issue.code}] {issue.message}")

            return DownloadResult(
                success=verification.ok,
                downloaded_files=downloaded,
                total_files=len(downloaded),
                duration_seconds=time.time() - start,
                skipped_files=self.skipped_files,
                pages_traversed=self.pages_traversed,
                verification=verification,
                error_code=None if verification.ok else "verification_failed",
                retryable=False if not verification.ok else None,
                errors=[] if verification.ok else ["verification_failed"],
            )
        except BrowserError as exc:
            if isinstance(exc, PaginationError):
                code = "pagination_failed"
                checkpoint(
                    "pagination", "failed", page=exc.page, target_page=exc.target_page,
                    source_result=exc.operation, files_confirmed=len(downloaded),
                    error_code=code, cause_types=exception_types(exc),
                )
            else:
                code = "browser_failed"
                checkpoint("browser", "failed", error_code=type(exc).__name__, cause_types=exception_types(exc))
            log.error("Browser download failed cause_types=%s", exception_types(exc), exc_info=True)
            return DownloadResult(
                success=False, downloaded_files=downloaded, total_files=len(downloaded),
                skipped_files=self.skipped_files, pages_traversed=self.pages_traversed,
                verification=VerificationResult(ok=False, issues=(VerificationIssue(code, str(exc)),)),
                duration_seconds=time.time() - start, error_code=code,
                retryable=True, errors=[code],
            )
        except Exception as e:
            checkpoint("download-pipeline", "failed", error_code=type(e).__name__,
                       cause_types=exception_types(e), files_confirmed=len(downloaded))
            log.error("Download pipeline failed", exc_info=True)
            return DownloadResult(
                success=False,
                downloaded_files=downloaded,
                errors=[str(e)],
                duration_seconds=time.time() - start,
            )

    def _navigate_to_stock_page(self, request: DownloadRequest) -> None:
        """Navigate to the stock detail page."""
        url = C.STOCK_PAGE_URL_TEMPLATE.format(
            stock_code=request.stock_code, org_id=request.org_id
        )
        if request.suffix:
            url += f"#{request.suffix}"

        log.info(f"Navigating to: {url}")
        if not self.browser.navigate(url):
            raise BrowserError(f"Failed to navigate to {url}")

    def _wait_for_page_load(self, *, tab_scoped: bool = False) -> None:
        """Poll until data links appear on the page (or in the active pane)."""
        for _ in range(C.PAGE_LOAD_MAX_ATTEMPTS):
            time.sleep(C.PAGE_LOAD_CHECK_INTERVAL)
            links = self._get_links(tab_scoped=tab_scoped)
            if links:
                return
            log.debug("Waiting for data links to load...")

    # Map URL suffix to sidebar menu text (cninfo uses el-menu-item now)
    _TAB_MENU_TEXT = {
        "latestAnnouncement": "最新公告",
        "periodicReports": "定期报告",
        "research": "调研",
    }

    def _switch_tab(self, suffix: str) -> bool:
        """Switch to the requested sidebar menu item and prove the scope.

        The requested tab must be *reachable and selected* before any link is
        read.  Two failure modes are refused instead of being papered over:

        * an unknown suffix has no menu mapping, so the caller's intended scope
          cannot be proven at all — that is a configuration error;
        * a mapped suffix whose menu item is missing means the page markup
          drifted; reading whichever tab is active would download another
          type/period.

        Verification uses the selected menu item's state and the active pane's
        links.  A page-level link count would report the default tab's
        documents.

        Returns True if the selected tab has content, False if it is empty or
        unreachable.
        """
        menu_text = self._TAB_MENU_TEXT.get(suffix)
        if menu_text is None:
            raise DownloadError(
                f"unsupported tab suffix {suffix!r}; known tabs: "
                f"{', '.join(sorted(self._TAB_MENU_TEXT))}"
            )

        for attempt in range(3):
            state = self.browser.select_menu_item(menu_text)
            if state == self.browser.TAB_MISSING:
                log.warning(
                    f"Tab switch attempt {attempt + 1}: menu item"
                    f" {menu_text!r} not found on this page"
                )
                time.sleep(C.CONTENT_LOAD_WAIT)
                continue

            time.sleep(C.CONTENT_LOAD_WAIT)

            if state == self.browser.TAB_INACTIVE:
                log.warning(
                    f"Tab switch attempt {attempt + 1}: another tab is still"
                    f" selected after clicking {menu_text!r}"
                )
                continue

            link_count = len(self.browser.find_active_tab_links())
            log.debug(f"Tab switch check: {link_count} links in the active pane")
            if link_count > 0:
                log.info(f"Tab '{suffix}' switched: {link_count} links found")
                break

            log.warning(f"Tab switch attempt {attempt + 1} failed, no links found")
        else:
            log.info(f"Tab '{suffix}' has no content — skipping")
            return False

        # Extra wait for latestAnnouncement tab (heavy SPA content)
        if suffix == "latestAnnouncement":
            # Wait for pagination element to render (not just links)
            for _ in range(10):
                time.sleep(C.SPA_CONTENT_WAIT)
                info = self.browser.get_current_page_info()
                total = info.get("total_pages", 1)
                if total > 1:
                    log.info(f"Pagination loaded: {total} pages")
                    break
                log.debug(f"Waiting for pagination... (total={total})")
            self._wait_for_page_load(tab_scoped=True)

        return True

    # ── Page Traversal ────────────────────────────────────────────────

    def _download_pages(self, request: DownloadRequest, downloaded: List[str]) -> None:
        def save_page(work, page, ordinal):
            self.pages_traversed = ordinal
            return self._download_page_links(work, page)

        download_pages(self.browser, save_page, self._wait_for_page_load, request, downloaded)


    # ── Link Processing ───────────────────────────────────────────────

    def _download_page_links(self, request: DownloadRequest, page: int) -> List[str]:
        """Match and download links on the current page."""
        links = self._get_links(tab_scoped=bool(request.suffix))
        checkpoint("page", "observed", page=page, candidate_count=len(links))
        log.info(f"Page {page}: found {len(links)} links")

        if not links:
            log.warning(f"No links on page {page}, saving debug screenshot")
            self.browser.take_screenshot(
                f"logs/debug_page_{request.stock_code}_p{page}.png"
            )

        downloaded: List[str] = []
        for text, href in links:
            if matches_excluded(text, request.excluded_keywords):
                log.debug(f"Skipping excluded: {text}")
                continue
            if matches_keywords(text, request.allowed_keywords):
                result = self._download_single_link(request, text, href, page=page)
                if result:
                    downloaded.append(result)
        return downloaded

    def _download_single_link(
        self, request: DownloadRequest, text: str, href: str, *, page: int | None = None,
    ) -> Optional[str]:
        """Download a single file."""
        target_name = clean_filename(text)
        save_dir = (
            Path(str(request.save_dir)) if request.save_dir else Path(self.save_dir)
        )
        company_dir = save_dir / (request.stock_name or f"Stock_{request.stock_code}")
        if request.save_subdir:
            # Build the destination from validated components so a
            # platform-specific separator never becomes part of a filename.
            dest = company_dir.joinpath(
                *subdir_components(request.save_subdir), f"{target_name}.pdf"
            )
        else:
            dest = company_dir / f"{target_name}.pdf"
        input_ref = "document-" + sha256(href.encode("utf-8")).hexdigest()

        # Skip if already exists
        if dest.exists() and dest.stat().st_size > C.MIN_FILE_SIZE:
            log.info(f"File exists, skipping: {dest}")
            self.skipped_files.append(str(dest))
            checkpoint("download", "reused", page=page, input_ref=input_ref)
            return str(dest)

        log.info(f"Downloading: {text}")
        checkpoint("download", "dispatching", page=page, input_ref=input_ref)
        try:
            transferred = self.browser.download_file(href, str(dest))
        except BrowserDownloadError as exc:
            checkpoint(
                "download", "failed", page=page, input_ref=input_ref, source_result=exc.phase,
                sent=exc.sent, error_code=type(exc).__name__, cause_types=exception_types(exc),
            )
            self._request_failures.append((text, str(exc)))
            self._failed_logger.record(
                request.stock_code, request.stock_name or "", text, href, str(exc),
            )
            return None
        if transferred:
            if dest.exists() and dest.stat().st_size > C.MIN_FILE_SIZE:
                self.download_count += 1
                checkpoint("download", "confirmed", page=page, input_ref=input_ref)
                time.sleep(C.POST_DOWNLOAD_WAIT)
                return str(dest)
            else:
                error_msg = f"File invalid or too small: {dest}"
                log.error(error_msg)
                self._request_failures.append((text, error_msg))
                self._failed_logger.record(
                    request.stock_code, request.stock_name or "", text, href, error_msg
                )
        else:
            self._request_failures.append((text, "download_file returned False"))
            self._failed_logger.record(
                request.stock_code,
                request.stock_name or "",
                text,
                href,
                "download_file returned False",
            )

        checkpoint("download", "failed", page=page, input_ref=input_ref)
        time.sleep(1)
        return None

    # ── Post-Download Verification ─────────────────────────────────────

    def _verify_downloads(self, request, downloaded, failures=None):
        return verify_downloads(request, downloaded, failures)

    def _get_links(self, *, tab_scoped: bool = False) -> List[Tuple[str, str]]:
        return get_links(self.browser, tab_scoped=tab_scoped)
