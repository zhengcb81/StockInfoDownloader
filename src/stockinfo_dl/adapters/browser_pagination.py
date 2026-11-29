"""Read and change the browser's observed page position."""

from typing import Any, Dict, Optional
import time

from ..domain import constants as C
from ..domain.exceptions import BrowserError, PaginationError
from ..observability.logger import log


def turn_page(page, current: int, destination: int, operation: str,
               selector: Optional[str], timeout: int, *, boundary: bool = False) -> bool:
    """Verify arrival before any caller may process the target page."""
    try:
        button = page.query_selector(selector) if selector else None
        if operation in ("last", "numbered") and (button is None or button.is_disabled()):
            button = next(
                (item for item in page.query_selector_all(".el-pager li.number")
                 if (item.text_content() or "").strip() == str(destination)),
                None,
            )
        if button is None or button.is_disabled():
            if boundary:
                return False
            raise RuntimeError("Expected pagination control is unavailable")
        button.click()
        page.wait_for_function(
            "(destination) => Number(document.querySelector('.el-pager .active')?.textContent) === destination",
            arg=destination, timeout=timeout * 1000,
        )
        time.sleep(C.PAGINATION_WAIT)
    except Exception as exc:
        raise PaginationError(operation, current, destination) from exc
    return True


def get_current_page_info(page) -> Dict[str, Any]:
    """Get current page number and total pages.

    The cninfo site uses Element UI pagination. The pager component
    (.el-pager) contains <li> elements for page numbers. The last <li>
    always shows the final page number, even when the full list is
    ellipsis-truncated (e.g. 1 2 3 4 ... 38).

    The total-record label is not a page count.
    """
    try:
        info = page.evaluate("""
            () => {
                const pager = document.querySelector('.el-pager');
                const active = pager ? pager.querySelector('.active') : null;

                // Strategy 1: last <li> in .el-pager gives the final page number
                let totalFromPager = 1;
                if (pager) {
                    const lis = pager.querySelectorAll('li.number');
                    if (lis.length > 0) {
                        const lastLi = parseInt(lis[lis.length - 1].textContent);
                        if (!isNaN(lastLi)) totalFromPager = lastLi;
                    }
                }

                return {
                    current_page: active ? parseInt(active.textContent) : 1,
                    total_pages: totalFromPager,
                };
            }
        """)
        current, total = info["current_page"], info["total_pages"]
        if type(current) is not int or type(total) is not int or not 1 <= current <= total:
            raise ValueError("Pagination returned inconsistent page numbers")
        return info
    except Exception as exc:
        log.error("Failed to read pagination info: %s", exc, exc_info=True)
        raise BrowserError(f"Failed to read pagination info: {exc}") from exc
