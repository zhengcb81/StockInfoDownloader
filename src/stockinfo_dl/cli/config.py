"""Configuration loader — reads JSON config with typed validation and defaults."""
import json
from pathlib import Path
from typing import Any, Dict, List

from ..domain.exceptions import ConfigError
from ..domain.settings import SidSettings
from ..observability.logger import log


def _read_raw_config(config_path: str, *, required: bool) -> Dict[str, Any] | None:
    path = Path(config_path)
    if not path.exists():
        if required:
            raise ConfigError(f"Config file not found: {config_path}")
        log.warning(f"Config file not found: {config_path}, using defaults")
        return None

    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        raise ConfigError(f"Cannot parse config file {config_path}: {e}") from e

    if not isinstance(raw, dict):
        raise ConfigError("Config file must contain a JSON object")
    return raw


def load_settings(config_path: str = "config.json", *, required: bool = False) -> SidSettings:
    """Load and validate typed :class:`SidSettings` from a JSON file."""
    raw = _read_raw_config(config_path, required=required)
    if raw is None:
        return SidSettings()
    return SidSettings.from_mapping(raw)


def load_config(config_path: str = "config.json", *, required: bool = False) -> Dict[str, Any]:
    """Load configuration from a JSON file.

    Returns a dict with all active keys populated with defaults if missing.
    Legacy user keys present in the file are preserved for backward
    compatibility, while dead keys are no longer injected into defaults.
    Raises ConfigError if the file exists but cannot be parsed or validated.
    """
    raw = _read_raw_config(config_path, required=required)
    if raw is None:
        return default_config()
    return _merge_defaults(raw)


def default_config() -> Dict[str, Any]:
    """Return default configuration with active keys only."""
    return SidSettings().to_dict()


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
    """Validate and merge user config over active defaults."""
    settings = SidSettings.from_mapping(raw)
    return settings.to_dict(extras=raw)
