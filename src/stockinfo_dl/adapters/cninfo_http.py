"""One HTTP and streamed file transport for CNINFO."""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
import hashlib
from http.client import IncompleteRead
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import time
from typing import Any
from urllib.parse import urlparse
import urllib.error
import urllib.request

from ..domain import constants as C
from ..domain.atomic_io import native_path, replace_file
from ..domain.cninfo_records import CninfoApiError
from ..domain.settings import DEFAULT_ENDPOINTS
from ..observability.runtime_steps import checkpoint
from ..ports.acquisition_budget import AcquisitionBudgetExceeded, ProviderAcquisitionBudget

ANNOUNCEMENT_API_ENDPOINT = DEFAULT_ENDPOINTS.announcement_api_url
TRANSPORT_HOSTS = DEFAULT_ENDPOINTS.transport_hosts
_READ_CHUNK_BYTES = 64 * 1024
_PDF_MAGIC = b"%PDF-"
_DEFAULT_RETRY_DELAYS = (0.5, 1.5)


def _is_transient_http_status(status: int | None) -> bool:
    return status == 429 or (status is not None and 500 <= status < 600)


def _looks_like_html(content_type: str, body: bytes) -> bool:
    if "text/html" in (content_type or "").lower():
        return True
    return body.lstrip()[:1] == b"<"


def _close_http_error(exc: urllib.error.HTTPError) -> None:
    close = getattr(exc, "close", None)
    if callable(close):
        close()


@dataclass(frozen=True)
class FetchedPdf:
    """One delivered PDF with the integrity facts measured while streaming it.

    ``byte_size`` / ``sha256`` and the ``%PDF-`` magic check are computed in the
    same pass that copies the response body to staging, so the transport is the
    single owner of "these are the bytes" and downstream callers never re-open
    the staged file to re-read or re-hash it (SID-G01).
    """

    path: Path
    byte_size: int
    sha256: str


@dataclass(frozen=True)
class _StreamIntegrity:
    """Facts accumulated during one streaming copy."""

    byte_size: int
    sha256: str
    prefix: bytes


class CninfoHttpTransport:
    """Own response deadlines, streaming, staging, and actual byte integrity."""

    def __init__(
        self,
        *,
        user_agent: str = C.USER_AGENTS[0],
        timeout_seconds: float = 20.0,
        announcement_endpoint: str | None = None,
        retry_delays: tuple[float, ...] | None = None,
    ) -> None:
        self._announcement_endpoint = announcement_endpoint or ANNOUNCEMENT_API_ENDPOINT
        self._user_agent = user_agent
        self._timeout = float(timeout_seconds)
        self._retry_delays = (
            _DEFAULT_RETRY_DELAYS
            if retry_delays is None
            else tuple(float(delay) for delay in retry_delays)
        )

    def _wait_for_retry(
        self,
        delay: float,
        budget: ProviderAcquisitionBudget | None,
    ) -> bool:
        """Sleep before retrying when the remaining budget still permits it."""
        if budget is not None:
            if budget.remaining_response_bytes <= 0:
                return False
            if budget.remaining_seconds <= delay:
                return False
        if delay > 0:
            time.sleep(delay)
        if budget is not None and (
            budget.remaining_seconds <= 0 or budget.remaining_response_bytes <= 0
        ):
            return False
        return True

    def fetch_pdf(
        self,
        transport_url: str,
        staging_dir: Path,
        *,
        expected_filename: str | None = None,
        budget: ProviderAcquisitionBudget | None = None,
    ) -> FetchedPdf:
        host = urlparse(transport_url).hostname
        if host not in TRANSPORT_HOSTS:
            raise CninfoApiError(
                f"transport_url host not allowed: {host!r}",
                error_code="transport_url_host_not_allowed",
                retryable=False,
            )
        staging_dir.mkdir(parents=True, exist_ok=True)
        allocated = staging_dir.resolve(strict=True)
        if not expected_filename:
            expected_filename = (
                Path(urlparse(transport_url).path).name or "document.pdf"
            )
        safe_name = expected_filename
        if not safe_name.lower().endswith(".pdf"):
            safe_name = f"{safe_name}.pdf"
        final_path = allocated / safe_name
        request = urllib.request.Request(
            transport_url,
            headers={
                "User-Agent": self._user_agent,
                "Accept": "application/pdf,*/*",
                "Referer": DEFAULT_ENDPOINTS.detail_page_base,
            },
            method="GET",
        )
        total_attempts = len(self._retry_delays) + 1
        for attempt in range(total_attempts):
            part_path: Path | None = None
            retry_error: CninfoApiError | None = None
            retry_cause: BaseException | None = None
            try:
                try:
                    if budget is not None:
                        budget.ensure_open()
                        if budget.remaining_response_bytes <= 0:
                            raise AcquisitionBudgetExceeded(
                                "acquisition response-byte budget exhausted"
                            )
                    timeout = (
                        self._timeout
                        if budget is None
                        else min(self._timeout, budget.remaining_seconds)
                    )
                    checkpoint("pdf-transport", "dispatching", sent="unknown")
                    with urllib.request.urlopen(request, timeout=timeout) as response:
                        status = response.status
                        checkpoint("pdf-transport", "headers_received", sent="sent", http_status=status)
                        content_type = response.headers.get("Content-Type", "")
                        with NamedTemporaryFile(
                            "wb", dir=native_path(allocated), prefix=".sid-", suffix=".part", delete=False
                        ) as stream:
                            part_path = Path(stream.name)
                            integrity = self._copy_response(response, stream, budget)
                            stream.flush()
                            os.fsync(stream.fileno())
                except urllib.error.HTTPError as exc:
                    checkpoint("pdf-transport", "headers_received", sent="sent", http_status=exc.code)
                    _close_http_error(exc)
                    error = CninfoApiError(
                        f"transport HTTP {exc.code}: {exc.reason}",
                        error_code="upstream_unavailable",
                        retryable=True,
                        http_status=exc.code,
                    )
                    if _is_transient_http_status(exc.code):
                        retry_error = error
                        retry_cause = exc
                    else:
                        raise error from exc
                except urllib.error.URLError as exc:
                    retry_error = CninfoApiError(
                        f"transport network: {exc.reason}",
                        error_code="upstream_unavailable",
                        retryable=True,
                    )
                    retry_cause = exc
                except TimeoutError as exc:
                    retry_error = CninfoApiError(
                        f"transport timeout: {exc}",
                        error_code="upstream_timeout",
                        retryable=True,
                    )
                    retry_cause = exc
                else:
                    if status < 200 or status >= 300:
                        error = CninfoApiError(
                            f"transport HTTP {status}",
                            error_code="upstream_unavailable",
                            retryable=True,
                            http_status=status,
                        )
                        if _is_transient_http_status(status):
                            retry_error = error
                        else:
                            raise error
                    elif "text/html" in (content_type or "").lower():
                        # Reject HTML challenge pages even with 200 status; retry
                        # transiently before failing.
                        retry_error = CninfoApiError(
                            "transport returned HTML (likely challenge/redirect page)",
                            error_code="upstream_unavailable",
                            retryable=True,
                            http_status=status,
                        )
                    else:
                        if integrity.byte_size <= C.MIN_FILE_SIZE:
                            raise CninfoApiError(
                                f"content too small: {integrity.byte_size} bytes <= MIN_FILE_SIZE={C.MIN_FILE_SIZE}",
                                error_code="content_too_small",
                                retryable=False,
                                http_status=status,
                            )
                        # Magic is verified on the bytes already streamed to staging: no
                        # second open of the delivered file is needed (SID-G01/SID-G12).
                        if integrity.prefix != _PDF_MAGIC:
                            raise CninfoApiError(
                                "content failed PDF magic validation (expecting %PDF- prefix)",
                                error_code="pdf_magic_invalid",
                                retryable=False,
                                http_status=status,
                            )
                        replace_file(part_path, final_path)
                        checkpoint("pdf-transport", "confirmed", sent="sent", files_confirmed=1)
                        return FetchedPdf(
                            path=final_path,
                            byte_size=integrity.byte_size,
                            sha256=integrity.sha256,
                        )
            finally:
                if part_path is not None:
                    with suppress(OSError):
                        part_path.unlink(missing_ok=True)
            assert retry_error is not None
            if attempt < len(self._retry_delays) and self._wait_for_retry(
                self._retry_delays[attempt], budget
            ):
                continue
            if retry_cause is not None:
                raise retry_error from retry_cause
            raise retry_error
        raise CninfoApiError(  # pragma: no cover - defensive
            "transport failed", error_code="upstream_unavailable", retryable=True
        )

    def get_json(
        self, url: str, *, budget: ProviderAcquisitionBudget | None = None
    ) -> dict:
        """GET one allowlisted JSON document through the same owned transport.

        Used for the official stock directory, which is the only CNINFO source
        that names a Beijing security's ``orgId`` (the full-text announcement
        query cannot, SID-G06).  The host allowlist, the response deadline and
        the byte budget are the same ones the announcement and PDF paths use.
        """
        host = urlparse(url).hostname
        if host not in TRANSPORT_HOSTS:
            raise CninfoApiError(
                f"public_json_url host not allowed: {host!r}",
                error_code="transport_url_host_not_allowed",
                retryable=False,
            )
        request = urllib.request.Request(
            url,
            method="GET",
            headers={
                "User-Agent": self._user_agent,
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                "Referer": DEFAULT_ENDPOINTS.base_referer_url,
            },
        )
        total_attempts = len(self._retry_delays) + 1
        for attempt in range(total_attempts):
            retry_error: CninfoApiError | None = None
            retry_cause: BaseException | None = None
            try:
                if budget is not None:
                    budget.ensure_open()
                    if budget.remaining_response_bytes <= 0:
                        raise AcquisitionBudgetExceeded(
                            "acquisition response-byte budget exhausted"
                        )
                timeout = (
                    self._timeout
                    if budget is None
                    else min(self._timeout, budget.remaining_seconds)
                )
                checkpoint("public-json", "dispatching", sent="unknown")
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    status = response.status
                    content_type = response.headers.get("Content-Type", "")
                    checkpoint("public-json", "headers_received", sent="sent", http_status=status)
                    body = (
                        response.read()
                        if budget is None
                        else self._read_bounded_response(response, budget)
                    )
            except urllib.error.HTTPError as exc:
                checkpoint("public-json", "headers_received", sent="sent", http_status=exc.code)
                _close_http_error(exc)
                error = CninfoApiError(
                    f"public JSON HTTP {exc.code}: {exc.reason}",
                    error_code="upstream_unavailable",
                    retryable=True,
                    http_status=exc.code,
                )
                if _is_transient_http_status(exc.code):
                    retry_error = error
                    retry_cause = exc
                else:
                    raise error from exc
            except urllib.error.URLError as exc:
                retry_error = CninfoApiError(
                    f"public JSON network: {exc.reason}",
                    error_code="upstream_unavailable",
                    retryable=True,
                )
                retry_cause = exc
            except TimeoutError as exc:
                retry_error = CninfoApiError(
                    f"public JSON timeout: {exc}",
                    error_code="upstream_timeout",
                    retryable=True,
                )
                retry_cause = exc
            else:
                if status != 200:
                    error = CninfoApiError(
                        f"public JSON HTTP {status}",
                        error_code="upstream_unavailable",
                        retryable=True,
                        http_status=status,
                    )
                    if _is_transient_http_status(status):
                        retry_error = error
                    else:
                        raise error
                elif "text/html" in (content_type or "").lower():
                    retry_error = CninfoApiError(
                        "public JSON endpoint returned HTML (likely challenge page)",
                        error_code="upstream_unavailable",
                        retryable=True,
                        http_status=status,
                    )
                else:
                    try:
                        payload = json.loads(body.decode("utf-8"))
                    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                        if _looks_like_html(content_type, body):
                            retry_error = CninfoApiError(
                                "public JSON endpoint returned an invalid JSON response",
                                error_code="schema_drift",
                                retryable=False,
                                http_status=status,
                            )
                            retry_cause = exc
                        else:
                            raise CninfoApiError(
                                "public JSON endpoint returned an invalid JSON response",
                                error_code="schema_drift",
                                retryable=False,
                                http_status=status,
                            ) from exc
                    else:
                        if not isinstance(payload, dict):
                            raise CninfoApiError(
                                f"public JSON root must be a JSON object, got {type(payload).__name__}",
                                error_code="schema_drift",
                                retryable=False,
                                http_status=status,
                            )
                        checkpoint("public-json", "observed", sent="sent")
                        return payload
            assert retry_error is not None
            if attempt < len(self._retry_delays) and self._wait_for_retry(
                self._retry_delays[attempt], budget
            ):
                continue
            if retry_cause is not None:
                raise retry_error from retry_cause
            raise retry_error
        raise CninfoApiError(  # pragma: no cover - defensive
            "public JSON failed", error_code="upstream_unavailable", retryable=True
        )

    def post_json(
        self,
        body_bytes: bytes,
        *,
        budget: ProviderAcquisitionBudget | None = None,
    ) -> dict:
        request = urllib.request.Request(
            self._announcement_endpoint,
            data=body_bytes,
            method="POST",
            headers={
                "User-Agent": self._user_agent,
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "Referer": DEFAULT_ENDPOINTS.stock_page_base,
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        total_attempts = len(self._retry_delays) + 1
        for attempt in range(total_attempts):
            retry_error: CninfoApiError | None = None
            retry_cause: BaseException | None = None
            try:
                if budget is not None:
                    budget.ensure_open()
                    if budget.remaining_response_bytes <= 0:
                        raise AcquisitionBudgetExceeded(
                            "acquisition response-byte budget exhausted"
                        )
                timeout = (
                    self._timeout
                    if budget is None
                    else min(self._timeout, budget.remaining_seconds)
                )
                checkpoint("api-transport", "dispatching", sent="unknown")
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    status = response.status
                    headers = getattr(response, "headers", None)
                    content_type = headers.get("Content-Type", "") if headers is not None else ""
                    checkpoint("api-transport", "headers_received", sent="sent", http_status=status)
                    body = (
                        response.read()
                        if budget is None
                        else self._read_bounded_response(response, budget)
                    )
            except urllib.error.HTTPError as exc:
                checkpoint("api-transport", "headers_received", sent="sent", http_status=exc.code)
                _close_http_error(exc)
                if exc.code == 429:
                    retry_error = CninfoApiError(
                        f"API rate limited (429): {exc.reason}",
                        error_code="rate_limited",
                        retryable=True,
                        http_status=429,
                    )
                    retry_cause = exc
                elif 500 <= exc.code < 600:
                    retry_error = CninfoApiError(
                        f"API upstream error (HTTP {exc.code}): {exc.reason}",
                        error_code="upstream_unavailable",
                        retryable=True,
                        http_status=exc.code,
                    )
                    retry_cause = exc
                elif 400 <= exc.code < 500:
                    raise CninfoApiError(
                        f"API client error (HTTP {exc.code}): {exc.reason}",
                        error_code="client_error",
                        retryable=False,
                        http_status=exc.code,
                    ) from exc
                else:
                    raise CninfoApiError(
                        f"API HTTP {exc.code}: {exc.reason}",
                        error_code="upstream_unavailable",
                        retryable=True,
                        http_status=exc.code,
                    ) from exc
            except urllib.error.URLError as exc:
                reason = getattr(exc, "reason", str(exc))
                # URLError wraps gaierror/timeout/etc; string-sniff for DNS
                reason_str = str(reason)
                if "getaddrinfo" in reason_str or "name or service" in reason_str.lower():
                    retry_error = CninfoApiError(
                        f"API DNS failure: {reason}",
                        error_code="upstream_unavailable",
                        retryable=True,
                    )
                elif "timed out" in reason_str.lower():
                    retry_error = CninfoApiError(
                        f"API timeout: {reason}",
                        error_code="upstream_timeout",
                        retryable=True,
                    )
                else:
                    retry_error = CninfoApiError(
                        f"API network: {reason}",
                        error_code="upstream_unavailable",
                        retryable=True,
                    )
                retry_cause = exc
            except TimeoutError as exc:
                retry_error = CninfoApiError(
                    f"API timeout: {exc}",
                    error_code="upstream_timeout",
                    retryable=True,
                )
                retry_cause = exc
            else:
                if status != 200:
                    error = CninfoApiError(
                        f"API HTTP {status}",
                        error_code="upstream_unavailable",
                        retryable=True,
                        http_status=status,
                    )
                    if _is_transient_http_status(status):
                        retry_error = error
                    else:
                        raise error
                else:
                    try:
                        payload = json.loads(body.decode("utf-8"))
                    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                        error = CninfoApiError(
                            "API returned an invalid JSON response",
                            error_code="schema_drift",
                            retryable=False,
                            http_status=status,
                        )
                        if _looks_like_html(content_type, body):
                            retry_error = error
                            retry_cause = exc
                        else:
                            raise error from exc
                    else:
                        if not isinstance(payload, dict):
                            raise CninfoApiError(
                                f"API root must be JSON object, got {type(payload).__name__}",
                                error_code="schema_drift",
                                retryable=False,
                                http_status=status,
                            )
                        return payload
            assert retry_error is not None
            if attempt < len(self._retry_delays) and self._wait_for_retry(
                self._retry_delays[attempt], budget
            ):
                continue
            if retry_cause is not None:
                raise retry_error from retry_cause
            raise retry_error
        raise CninfoApiError(  # pragma: no cover - defensive
            "API transport failed", error_code="upstream_unavailable", retryable=True
        )

    @staticmethod
    def _declared_length(response: Any) -> int | None:
        raw = response.headers.get("Content-Length")
        if raw is None:
            return None
        try:
            length = int(raw)
        except (TypeError, ValueError):
            return None
        return length if length >= 0 else None

    @classmethod
    def _copy_response(
        cls,
        response: Any,
        destination: Any,
        budget: ProviderAcquisitionBudget | None,
    ) -> _StreamIntegrity:
        """Stream one response body once, measuring it as it is written.

        The SHA-256 digest and the leading bytes are accumulated from the same
        chunks that reach ``destination``, so the byte identity and the PDF
        magic check cost no extra file read (SID-G01).
        """
        declared = cls._declared_length(response)
        if budget is not None and declared is not None and declared > budget.remaining_response_bytes:
            raise AcquisitionBudgetExceeded(
                "declared response size exceeds remaining response-byte budget"
            )
        digest = hashlib.sha256()
        prefix = b""
        total = 0
        while declared is None or total < declared:
            requested = _READ_CHUNK_BYTES
            if declared is not None:
                requested = min(requested, declared - total)
            if budget is not None:
                budget.ensure_open()
                requested = min(requested, budget.remaining_response_bytes)
                if requested <= 0:
                    # Probing for EOF without a declared length would exceed the cap.
                    raise AcquisitionBudgetExceeded(
                        "response-byte budget exhausted before body completion"
                    )
            try:
                chunk = response.read(requested)
            except IncompleteRead as exc:
                if budget is not None:
                    budget.consume_response_bytes(len(exc.partial))
                raise CninfoApiError(
                    "response body was truncated",
                    error_code="upstream_unavailable",
                    retryable=True,
                ) from exc
            if not chunk:
                break
            if budget is not None:
                if len(chunk) > requested:
                    raise AcquisitionBudgetExceeded(
                        "provider transport returned more bytes than requested"
                    )
                budget.consume_response_bytes(len(chunk))
            destination.write(chunk)
            digest.update(chunk)
            if len(prefix) < len(_PDF_MAGIC):
                prefix += chunk[: len(_PDF_MAGIC) - len(prefix)]
            total += len(chunk)
        if declared is not None and total != declared:
            raise CninfoApiError(
                "response ended before declared Content-Length",
                error_code="upstream_unavailable",
                retryable=True,
            )
        return _StreamIntegrity(
            byte_size=total, sha256=digest.hexdigest(), prefix=prefix
        )

    @classmethod
    def _read_bounded_response(
        cls, response: Any, budget: ProviderAcquisitionBudget
    ) -> bytes:
        from io import BytesIO

        buffer = BytesIO()
        cls._copy_response(response, buffer, budget)
        return buffer.getvalue()
