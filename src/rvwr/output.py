"""Persist review history and atomically replace the latest result."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile


def timestamp():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def write(root, result):
    directory = Path(root) / ".rvwr"
    history = directory / "history"
    history.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = json.dumps(result, indent=2, ensure_ascii=True) + "\n"
    prefix = result["timestamp"].replace(":", "").replace("-", "") + "-"
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=history, prefix=prefix, suffix=".json", delete=False) as snapshot:
        snapshot.write(data)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, prefix="review-", suffix=".tmp", delete=False) as latest:
            temporary = latest.name
            latest.write(data)
        os.replace(temporary, directory / "review.json")
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)
