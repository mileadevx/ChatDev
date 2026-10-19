"""Shared server configuration constants."""

import os
from pathlib import Path

YAML_DIR = Path("yaml_instance")
WARE_HOUSE_DIR = Path("WareHouse")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


MAX_UPLOAD_BYTES = _env_int("MAC_MAX_UPLOAD_BYTES", 50 * 1024 * 1024)
MAX_BATCH_BYTES = _env_int("MAC_MAX_BATCH_BYTES", 10 * 1024 * 1024)
MAX_BATCH_PARALLEL = _env_int("MAC_MAX_BATCH_PARALLEL", 16)
