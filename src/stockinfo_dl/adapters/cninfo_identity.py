"""Read-only org-id cache, atomic runtime cache, and bounded official resolution.

The company-wiki provider resolves an org id without touching the
browser-backed ``StockDownloader.mapping`` / ``src.orgid`` chain:

1. the org id already present on the request;
2. the historical read-only ``stock_orgid_mapping.json`` cache, located with
   the exact candidate order the legacy ``MappingManager`` used (never written);
3. an atomic runtime cache file under the state/temp directory (never inside
   tracked repository files);
4. one official cninfo identity query issued by the same
   ``CninfoAnnouncementClient`` and charged to the same
   ``ProviderAcquisitionBudget`` as the announcement pages, whose resolved
   ``orgId`` is persisted to the runtime cache for subsequent calls.

A cache hit is only a *clue*: the official candidate is still validated against
security code, BSE migration rules, period, publication date and completeness
by the announcement filters.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
from tempfile import gettempdir
from typing import TYPE_CHECKING, Any

from ..domain import constants as C
from ..domain.atomic_io import atomic_text, exclusive_file, native_path
from ..observability.logger import log
from ..domain.string_utils import standardize_stock_code

if TYPE_CHECKING:
    from ..ports.acquisition_budget import ProviderAcquisitionBudget
    from ..adapters.cninfo_api import CninfoAnnouncementClient

ENV_ORGID_CACHE_FILE = "SID_ORGID_CACHE_FILE"
_ENV_STATE_ROOT = "RESEARCH_FEEDBACK_STATE_ROOT"
_RUNTIME_CACHE_FILENAME = "orgid_runtime_cache.json"
_ORG_ID_PATTERN = re.compile(r"\A[A-Za-z0-9_-]{1,128}\Z")


def _valid_org_id(value: Any) -> str | None:
    """Return ``value`` only when it is a well-formed ASCII CNINFO orgId."""
    if not isinstance(value, str):
        return None
    if not _ORG_ID_PATTERN.fullmatch(value):
        return None
    return value


def _user_cache_tag() -> str:
    getuid = getattr(os, "getuid", None)
    if callable(getuid):
        return str(getuid())
    raw_user = os.environ.get("USERNAME") or os.environ.get("USER") or "user"
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", raw_user).strip("_")
    return cleaned or "user"


def candidate_paths(mapping_file: str | Path | None = None) -> list[Path]:
    """Legacy cache candidate order: explicit file, then src, cwd, configs."""
    if mapping_file:
        return [Path(mapping_file)]
    package_parent = Path(__file__).resolve().parents[2]
    legacy = [package_parent / C.DEFAULT_MAPPING_FILE] if package_parent.name == "src" else []
    return [*legacy, Path(C.DEFAULT_MAPPING_FILE), Path("configs") / C.DEFAULT_MAPPING_FILE]


def default_runtime_cache_path() -> Path:
    """Return a user/isolation-scoped runtime cache path outside tracked repo files.

    Resolution order:
    1. ``SID_ORGID_CACHE_FILE``;
    2. ``RESEARCH_FEEDBACK_STATE_ROOT``;
    3. ``LOCALAPPDATA`` (Windows) / ``XDG_CACHE_HOME`` or ``XDG_STATE_HOME``;
    4. per-user directory ``<tempdir>/stockinfo-dl-simple-<uid>`` (``0o700`` on POSIX).
    """
    explicit = os.environ.get(ENV_ORGID_CACHE_FILE, "").strip()
    if explicit:
        return Path(explicit)
    state_dir = os.environ.get(_ENV_STATE_ROOT, "").strip()
    if state_dir:
        return Path(state_dir) / _RUNTIME_CACHE_FILENAME
    env_candidates = (
        ("LOCALAPPDATA", "XDG_CACHE_HOME", "XDG_STATE_HOME")
        if sys.platform == "win32"
        else ("XDG_CACHE_HOME", "XDG_STATE_HOME")
    )
    for env_name in env_candidates:
        base = os.environ.get(env_name, "").strip()
        if base:
            return Path(base) / "stockinfo-dl-simple" / _RUNTIME_CACHE_FILENAME
    return Path(gettempdir()) / f"stockinfo-dl-simple-{_user_cache_tag()}" / _RUNTIME_CACHE_FILENAME


def _select_path(mapping_file: str | Path | None) -> Path:
    paths = candidate_paths(mapping_file)
    if mapping_file:
        return paths[0]
    return next((path for path in paths if path.exists()), paths[0])


def _read_entries(path: Path) -> dict[str, str]:
    resolved = native_path(path)
    if not resolved.exists():
        return {}
    try:
        raw: Any = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.warning("Failed to read org-id cache", exc_info=True)
        return {}
    if not isinstance(raw, dict):
        log.warning("Ignoring org-id cache whose root is not a JSON object")
        return {}
    entries: dict[str, str] = {}
    for stock_code, item in raw.items():
        if not isinstance(item, dict):
            continue
        org_id = _valid_org_id(item.get("orgId") or item.get("org_id"))
        if org_id is None:
            continue
        entries[str(stock_code)] = org_id
    return entries


class LocalOrgIdCache:
    """Read-only ``stock_code → org_id`` lookup over the legacy cache files."""

    def __init__(self, mapping_file: str | Path | None = None) -> None:
        self._path = _select_path(mapping_file)
        self._entries: dict[str, str] | None = None

    @property
    def path(self) -> Path:
        return self._path

    def get_org_id(self, stock_code: str) -> str | None:
        code = standardize_stock_code(stock_code)
        if not code:
            return None
        if self._entries is None:
            self._entries = _read_entries(self._path)
        return self._entries.get(code)


class RuntimeOrgIdCache:
    """Atomic read/write runtime ``stock_code → org_id`` cache outside the repo."""

    def __init__(self, cache_file: str | Path | None = None) -> None:
        self._path = Path(cache_file) if cache_file is not None else default_runtime_cache_path()
        self._entries: dict[str, str] | None = None

    @property
    def path(self) -> Path:
        return self._path

    def _ensure_private_parent(self) -> None:
        parent = native_path(self._path.parent)
        parent.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            try:
                resolved_parent = self._path.parent.resolve()
                temp_root = Path(gettempdir()).resolve()
            except OSError:
                return
            if resolved_parent.parent == temp_root and resolved_parent.name.startswith(
                "stockinfo-dl-simple-"
            ):
                os.chmod(parent, 0o700)

    def get_org_id(self, stock_code: str) -> str | None:
        code = standardize_stock_code(stock_code)
        if not code:
            return None
        if self._entries is None:
            self._entries = _read_entries(self._path)
        return self._entries.get(code)

    def put_org_id(self, stock_code: str, org_id: str) -> bool:
        code = standardize_stock_code(stock_code)
        clean_org_id = _valid_org_id(org_id)
        if not code or clean_org_id is None:
            return False
        try:
            self._ensure_private_parent()
            with exclusive_file(self._path):
                current = _read_entries(self._path)
                if current.get(code) == clean_org_id:
                    self._entries = current
                    return True
                current[code] = clean_org_id
                payload = {
                    key: {"orgId": value} for key, value in sorted(current.items())
                }
                with atomic_text(self._path) as stream:
                    json.dump(payload, stream, ensure_ascii=False, sort_keys=True)
                    stream.write("\n")
                self._entries = current
                return True
        except (OSError, ValueError):
            log.debug("Failed to persist runtime org-id cache", exc_info=True)
            return False


class OrgIdIdentityResolver:
    """Resolves org id from request → local cache → runtime cache → official query."""

    def __init__(
        self,
        *,
        client: "CninfoAnnouncementClient",
        cache: LocalOrgIdCache | None = None,
        runtime_cache: RuntimeOrgIdCache | None = None,
    ) -> None:
        self._client = client
        self._cache = cache
        self._runtime_cache = runtime_cache

    @property
    def cache(self) -> LocalOrgIdCache:
        if self._cache is None:
            self._cache = LocalOrgIdCache()
        return self._cache

    @property
    def runtime_cache(self) -> RuntimeOrgIdCache:
        if self._runtime_cache is None:
            self._runtime_cache = RuntimeOrgIdCache()
        return self._runtime_cache

    def resolve_org_id(
        self,
        stock_code: str,
        *,
        budget: "ProviderAcquisitionBudget | None" = None,
    ) -> str | None:
        code = standardize_stock_code(stock_code)
        if not code:
            return None
        cached = self.cache.get_org_id(code)
        if cached:
            return cached
        runtime_cached = self.runtime_cache.get_org_id(code)
        if runtime_cached:
            return runtime_cached
        resolved = self._client.resolve_org_id(code, budget=budget)
        valid = _valid_org_id(resolved)
        if valid is not None:
            self.runtime_cache.put_org_id(code, valid)
        return resolved


__all__ = [
    "ENV_ORGID_CACHE_FILE",
    "LocalOrgIdCache",
    "OrgIdIdentityResolver",
    "RuntimeOrgIdCache",
    "candidate_paths",
    "default_runtime_cache_path",
]
