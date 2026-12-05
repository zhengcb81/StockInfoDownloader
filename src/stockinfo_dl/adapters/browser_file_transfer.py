"""Own one Playwright document-page download and atomic file handoff."""

from contextlib import suppress
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from ..domain import constants as C
from ..domain.exceptions import BrowserDownloadError
from ..feedback.feedback_files import native_path, replace_file
from ..observability.logger import log
from ..observability.runtime_steps import checkpoint, exception_types

# Playwright is an optional runtime dependency; keep its import last so the
# fallback binding cannot push later imports below module-level statements.
PlaywrightTimeoutError: type[Exception]
try:
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
except ImportError:
    PlaywrightTimeoutError = TimeoutError


def _save_download(download: Any, target: Path) -> None:
    temporary = None
    try:
        with NamedTemporaryFile(dir=target.parent, suffix=".part", delete=False) as stream:
            temporary = Path(stream.name)
        download.save_as(temporary)
        if temporary.stat().st_size <= C.MIN_FILE_SIZE:
            raise OSError("Downloaded data is incomplete")
        replace_file(temporary, target)
    except Exception as error:
        raise BrowserDownloadError("staging", "sent") from error
    finally:
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)


def _direct_download(detail: Any, url: str) -> Any:
    try:
        with detail.expect_download(timeout=10000) as received:
            detail.goto(url, wait_until="domcontentloaded", timeout=C.PAGE_LOAD_TIMEOUT * 1000)
        return received.value
    except Exception as error:
        if "Download is starting" not in str(error):
            raise BrowserDownloadError("direct", "unknown") from error
        try:
            return detail.wait_for_event("download", timeout=5000)
        except Exception as unfinished:
            raise BrowserDownloadError("direct", "sent") from unfinished


def _button_download(detail: Any, timeout: int) -> Any:
    selectors = (
        "button:has-text('公告下载')", "a:has-text('下载')", ".download-link",
        "button:has-text('下载')", "a:has-text('公告下载')",
    )
    try:
        button = next(
            (node for selector in selectors
             if (node := detail.query_selector(selector)) and node.is_visible()),
            None,
        )
        if button is None:
            for selector in selectors:
                try:
                    button = detail.wait_for_selector(selector, timeout=3000, state="visible")
                except PlaywrightTimeoutError:
                    continue
                if button:
                    break
        if button is None:
            raise LookupError("No download button was exposed")
        with detail.expect_download(timeout=timeout * 1000) as received:
            button.click()
        return received.value
    except Exception as cause:
        raise BrowserDownloadError("button", "unknown") from cause


def download_file(context, url: str, save_path: str, timeout: int = 60) -> bool:
    """Fetch into an independent detail page and commit only complete bytes."""
    target = native_path(Path(save_path))
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        detail = context.new_page()
    except Exception as cause:
        raise BrowserDownloadError("setup", "not_sent") from cause
    try:
        try:
            download = _direct_download(detail, url)
        except BrowserDownloadError as error:
            checkpoint("direct-download", "failed", sent=error.sent, cause_types=exception_types(error))
            if error.sent == "sent":
                raise
            download = _button_download(detail, timeout)
        _save_download(download, target)
        return True
    finally:
        try:
            detail.close()
        except Exception:
            log.warning("Could not close document page", exc_info=True)
