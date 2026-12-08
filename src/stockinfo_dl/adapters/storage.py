"""Simple JSON file storage."""
import json
from pathlib import Path
from typing import Any, Dict, cast

from ..domain.atomic_io import atomic_text
from ..domain.exceptions import MappingError
from ..observability.logger import log


class JsonStorage:
    """Read/write JSON files with error handling."""

    def __init__(self, file_path: str):
        self.file_path = Path(file_path)

    def load(self) -> Dict[str, Any]:
        """Load data from JSON file.

        Raises:
            MappingError: if the file exists but cannot be parsed as valid JSON.
            FileNotFoundError: if the file does not exist.
        """
        if not self.file_path.exists():
            return {}
        try:
            with open(self.file_path, "r", encoding="utf-8") as f:
                return cast(Dict[str, Any], json.load(f))
        except json.JSONDecodeError as e:
            raise MappingError(f"Corrupted JSON file {self.file_path}: {e}") from e
        except Exception as e:
            log.error("Stock mapping storage read failed", exc_info=True)
            raise MappingError(f"Failed to load JSON {self.file_path}: {e}") from e

    def save(self, data: Dict[str, Any]) -> bool:
        """Save data to JSON file atomically with fsync and Windows retry."""
        try:
            payload = json.dumps(data, ensure_ascii=False, indent=2)
            with atomic_text(self.file_path) as f:
                f.write(payload)
            return True
        except Exception:
            log.error("Stock mapping storage write failed", exc_info=True)
            return False
