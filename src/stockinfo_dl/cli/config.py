"""Configuration loader — reads JSON config with sensible defaults."""
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..domain import constants as C
from ..domain.exceptions import ConfigError
from ..observability.logger import log


def load_config(config_path: str = "config.json", *, required: bool = False) -> Dict[str, Any]:
    """Load configuration from a JSON file.

    Returns a dict with all expected keys populated with defaults if missing.
    Raises ConfigError if the file exists but cannot be parsed.
    """
    path = Path(config_path)
    if not path.exists():
        if required:
            raise ConfigError(f"Config file not found: {config_path}")
        log.warning(f"Config file not found: {config_path}, using defaults")
        return default_config()

    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        raise ConfigError(f"Cannot parse config file {config_path}: {e}") from e

    if not isinstance(raw, dict):
        raise ConfigError("Config file must contain a JSON object")
    return _merge_defaults(raw)


def default_config() -> Dict[str, Any]:
    """Return default configuration."""
    return {
        "save_dir": C.DEFAULT_SAVE_DIR,
        "headless": True,
        "max_retries": 3,
        "timeout_seconds": 180,
        "browser": {"strategy": "playwright", "headless": True},
        "download": {
            "max_pages": 5,
            # Discovery-only optional page cap for the company-wiki CNINFO
            # adapter.  ``None`` reads the configured window to the end
            # (SID-G03); the legacy browser ``max_pages`` above is untouched.
            "discovery_max_pages": None,
            "download_delay": 0.5,
        },
        "anti_crawler": {
            "enabled": True,
            "base_delay": 1.0,
            "random_delay_range": list(C.DEFAULT_DELAY_RANGE),
        },
        "logging": {
            "level": "INFO",
            "log_to_file": True,
            "log_file": f"{C.DEFAULT_LOG_DIR}/downloader.log",
        },
        "pages": [],
        "companies": [],
        "test_cases": [],
    }


def load_companies(path: str) -> List[Dict[str, str]]:
    """Load a company list from a plain-text file.

    One company per line.  Format: ``stock_code [company_name]``
    (company_name is optional).  Lines starting with ``#`` are comments;
    blank lines are skipped.

    Returns a list of dicts, each with at least ``stock_code`` and
    optionally ``company_name``.

    Raises ConfigError if the file does not exist or cannot be read.  A read
    failure keeps the native OS/decoding error as ``__cause__`` so the launch
    can report one typed entry error with its original cause chain.
    """
    p = Path(path)
    if not p.exists():
        raise ConfigError(f"Companies file not found: {path}")

    try:
        text = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(
            f"Cannot read companies file {path}: {type(e).__name__}"
        ) from e

    companies: List[Dict[str, str]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)  # split on whitespace, max 2 parts
        stock_code = parts[0]
        entry: Dict[str, str] = {"stock_code": stock_code}
        if len(parts) > 1:
            entry["company_name"] = parts[1]
        companies.append(entry)

    return companies


def _merge_defaults(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Merge user config over defaults."""
    defaults = default_config()
    merged = {**defaults, **raw}

    # Deep merge nested dicts
    for key in ("browser", "download", "anti_crawler", "logging"):
        if key in raw and isinstance(raw[key], dict):
            merged[key] = {**defaults.get(key, {}), **raw[key]}

    return merged
