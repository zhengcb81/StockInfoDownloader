"""Deterministic clock for provider-budget unit tests on every platform."""
from dataclasses import dataclass
from urllib.parse import parse_qs
import json

import pytest


@dataclass
class AcquisitionTestClock:
    seconds: float = 100.0

    def monotonic(self) -> float:
        return self.seconds

    def advance(self, seconds: float) -> None:
        self.seconds += seconds


@pytest.fixture
def acquisition_clock(monkeypatch):
    clock = AcquisitionTestClock()
    monkeypatch.setattr("src.stockinfo_dl.ports.acquisition_budget.time", clock)
    return clock


# ---------------------------------------------------------------------------
# SID-G8 six-page replay helpers (offline cninfo announcement transports)
# ---------------------------------------------------------------------------

_REPLAY_MS = 1742832000000  # 2025-03-25 China disclosure time
_REPLAY_TITLE = "示例公司2024年年度报告"


def replay_row(announcement_id, *, sec_name="示例公司", title=_REPLAY_TITLE,
               ms=_REPLAY_MS, sec_code="600000", org_id="gshk0001211"):
    """One realistic annual-report row on the official wire schema."""
    return {
        "announcementId": str(announcement_id),
        "announcementTime": ms,
        "announcementTitle": title,
        "secCode": sec_code,
        "secName": sec_name,
        "orgId": org_id,
        "adjunctType": "PDF",
        "adjunctUrl": f"finalpage/2025-03-25/{announcement_id}.PDF",
    }


def build_six_page_replay():
    """Six pages mirroring the SID-G03/G05 regression shape.

    30 raw rows on pages 1-5, 11 on page 6 (161 raw rows, declared total
    drifting 160 → 161 from page 3).  Page 2 repeats page 1's third
    announcement id with a changed secName (cross-page overlap); page 6
    carries one bad row missing ``adjunctUrl``.

    Returns ``(pages, expected_ids)`` where ``pages`` maps pageNum → payload
    and ``expected_ids`` is the sorted tuple of the 159 unique valid ids.
    """
    pages: dict[str, dict] = {}
    counter = iter(range(920000001, 920000281))
    page_one = [replay_row(next(counter)) for _ in range(30)]
    page_two_unique = [replay_row(next(counter)) for _ in range(29)]
    duplicate_row = dict(page_one[2])
    duplicate_row["secName"] = "示例股份"  # cross-page overlap, renamed
    pages_three_to_five = [
        [replay_row(next(counter)) for _ in range(30)] for _ in range(3)
    ]
    page_six_valid = [replay_row(next(counter)) for _ in range(10)]
    bad_row = {
        "announcementId": str(next(counter)),
        "announcementTime": _REPLAY_MS,
        "announcementTitle": _REPLAY_TITLE,
        "secCode": "600000",
        "secName": "示例公司",
        "orgId": "gshk0001211",
        "adjunctType": "PDF",
        # missing adjunctUrl → row-level invalid
    }
    ordered_pages = [
        page_one,
        page_two_unique + [duplicate_row],
        *pages_three_to_five,
        page_six_valid + [bad_row],
    ]
    for page_num, rows in enumerate(ordered_pages, start=1):
        pages[str(page_num)] = {
            "totalRecordNum": 160 if page_num <= 2 else 161,
            "totalpages": 6,
            "hasMore": page_num < 6,
            "announcements": rows,
        }
    expected_ids = tuple(
        row["announcementId"]
        for page in ordered_pages
        for row in page
        if "adjunctUrl" in row
    )
    expected_unique = sorted(set(expected_ids))
    assert len(expected_unique) == 159  # 160 valid rows, one cross-page overlap
    return pages, tuple(expected_unique)


class ReplayTransport:
    """Offline ``urllib.request.urlopen`` stand-in for announcement queries.

    Serves ``pages`` by pageNum for category-scoped posts and ``probe_page``
    for the category-free window probe, recording every parsed request.
    """

    def __init__(self, *, pages, probe_page=None):
        self.pages = {str(key): value for key, value in pages.items()}
        self.probe_page = probe_page
        self.requests: list[dict[str, list[str]]] = []
        self.bodies: list[bytes] = []

    def __call__(self, request, *args, **kwargs):
        params = parse_qs(
            (getattr(request, "data", None) or b"").decode("utf-8"),
            keep_blank_values=True,
        )
        self.requests.append(params)
        category = params.get("category", [""])[0]
        if category == "" and self.probe_page is not None:
            payload = self.probe_page
        else:
            page_num = params["pageNum"][0]
            if page_num not in self.pages:
                raise AssertionError(
                    f"provider requested page {page_num} outside replay pages "
                    f"{sorted(self.pages)}"
                )
            payload = self.pages[page_num]
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.bodies.append(body)
        return _ReplayResponse(body)


class _ReplayResponse:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.offset = 0
        self.status = 200
        self.headers = {
            "Content-Type": "application/json;charset=UTF-8",
            "Content-Length": str(len(body)),
        }

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            chunk = self.body[self.offset:]
        else:
            chunk = self.body[self.offset:self.offset + size]
        self.offset += len(chunk)
        return chunk

    def __enter__(self) -> "_ReplayResponse":
        return self

    def __exit__(self, *_args: object) -> bool:
        return False
