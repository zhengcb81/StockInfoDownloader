"""Browse announcement pages in requested order, retaining tab scope."""

from typing import List, Tuple

from ..domain import constants as C
from ..domain.models import DownloadRequest
from ..domain.exceptions import PaginationError
from ..observability.logger import log
from ..observability.runtime_steps import checkpoint
import time


def download_pages(browser, download_page, wait_for_page, request: DownloadRequest, downloaded: List[str]) -> None:
    """Keep confirmed files with the owner even when a later page fails."""
    if request.reverse_order:
        download_reverse(browser, download_page, wait_for_page, request, downloaded)
    else:
        download_forward(browser, download_page, wait_for_page, request, downloaded)


def download_forward(browser, download_page, wait_for_page, request: DownloadRequest, downloaded: List[str]) -> None:
    """Download from page 1 forward."""
    for page in range(1, request.max_pages + 1):
        log.info(f"Processing page {page}...")
        downloaded.extend(download_page(request, page, page))
        if page == request.max_pages:
            checkpoint("pagination", "limit_reached", page=page)
            break
        checkpoint("pagination", "advancing", page=page, target_page=page + 1)
        if not browser.go_to_next_page():
            checkpoint("pagination", "last_page", page=page)
            break
        checkpoint("pagination", "observed", page=page + 1)
        wait_for_page(tab_scoped=bool(request.suffix))


def download_reverse(browser, download_page, wait_for_page, request: DownloadRequest, downloaded: List[str]) -> None:
    """Download from the observed last page backward."""
    page_info = browser.get_current_page_info()
    current_page, total_pages = page_info["current_page"], page_info["total_pages"]
    if current_page != total_pages:
        checkpoint("pagination", "advancing", page=current_page, target_page=total_pages)
        if not browser.go_to_last_page():
            raise PaginationError("last", current_page, total_pages)
        wait_for_page(tab_scoped=bool(request.suffix))
        current_page = total_pages
        checkpoint("pagination", "observed", page=current_page)

    pages_to_check = min(request.max_pages, current_page)
    for i in range(pages_to_check):
        page = current_page - i
        log.info(f"Processing page {page}/{total_pages}...")
        current_files = download_page(request, page, i + 1)
        downloaded.extend(current_files)
        if current_files and request.allowed_keywords:
            checkpoint("pagination", "matched", page=page)
            break
        if i == pages_to_check - 1:
            checkpoint("pagination", "first_page" if page == 1 else "limit_reached", page=page)
            break
        checkpoint("pagination", "advancing", page=page, target_page=page - 1)
        if not browser.go_to_previous_page():
            raise PaginationError("previous", page, page - 1)
        wait_for_page(tab_scoped=bool(request.suffix))
        checkpoint("pagination", "observed", page=page - 1)


def get_links(browser, *, tab_scoped: bool = False) -> List[Tuple[str, str]]:
    """Extract detail links, optionally scoped to the active tab pane.

    When a tab is selected the extraction stays inside that pane.  Falling
    back to the whole page would silently download another type/period
    from a tab the caller never asked for.
    """
    results: List[Tuple[str, str]] = []

    if tab_scoped:
        pairs = browser.find_active_tab_links()
    else:
        elements = browser.find_elements(C.DETAIL_LINKS_XPATH, by="xpath")
        # Fallback to all <a> tags (unscoped navigation only)
        if not elements:
            elements = browser.find_elements("a")
        pairs = []
        for el in elements:
            try:
                pairs.append(
                    (
                        browser.get_attribute(el, "href") or "",
                        browser.get_text(el).strip(),
                    )
                )
            except Exception:
                log.debug("Browser document link extraction failed", exc_info=True)

    for href, text in pairs:
        if "/detail" not in href or not text:
            continue
        abs_url = href if href.startswith("http") else C.BASE_URL + href
        results.append((text, abs_url))

    return results
