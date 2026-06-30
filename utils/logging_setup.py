"""
Structured logging to both stdout (human-readable) and a JSON-lines file.

Each JSON log line contains:
  timestamp_utc, level, package_id, stage, message, duration_ms
"""

import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from utils.common import LOGS_DIR


class JSONLinesHandler(logging.Handler):
    """Writes one JSON object per log record to a .jsonl file."""

    def __init__(self, filepath: Path):
        super().__init__()
        filepath.parent.mkdir(parents=True, exist_ok=True)
        self._fp = open(filepath, "a", encoding="utf-8")

    def emit(self, record: logging.LogRecord):
        try:
            entry = {
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "level": record.levelname,
                "package_id": getattr(record, "package_id", None),
                "stage": getattr(record, "stage", None),
                "message": record.getMessage(),
                "duration_ms": getattr(record, "duration_ms", None),
            }
            self._fp.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self._fp.flush()
        except Exception:
            self.handleError(record)

    def close(self):
        self._fp.close()
        super().close()


class StdoutFormatter(logging.Formatter):
    """Compact human-readable format for terminal output."""

    def format(self, record: logging.LogRecord):
        ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
        pkg = getattr(record, "package_id", "")
        stage = getattr(record, "stage", "")
        dur = getattr(record, "duration_ms", "")
        prefix = f"[{ts}] {record.levelname:<7}"
        if pkg:
            prefix += f" [{pkg}]"
        if stage:
            prefix += f" ({stage})"
        msg = f"{prefix} {record.getMessage()}"
        if dur is not None and dur != "":
            msg += f"  [{dur}ms]"
        return msg


def setup_logger(script_name: str) -> logging.Logger:
    """
    Configure and return a logger that writes to:
      1. stdout  (human-readable)
      2. logs/<script_name>.jsonl  (structured JSON-lines)
    """
    logger = logging.getLogger(script_name)
    logger.setLevel(logging.DEBUG)

    # Prevent duplicate handlers on re-import
    if logger.handlers:
        return logger

    # Stdout handler
    sh = logging.StreamHandler(sys.stdout)
    sh.setLevel(logging.INFO)
    sh.setFormatter(StdoutFormatter())
    logger.addHandler(sh)

    # JSONL file handler
    jsonl_path = LOGS_DIR / f"{script_name}.jsonl"
    jh = JSONLinesHandler(jsonl_path)
    jh.setLevel(logging.DEBUG)
    logger.addHandler(jh)

    return logger


def log_event(
    logger: logging.Logger,
    level: int,
    message: str,
    *,
    package_id: str | None = None,
    stage: str | None = None,
    duration_ms: float | None = None,
):
    """Helper to emit a log record with structured extra fields."""
    extra = {
        "package_id": package_id,
        "stage": stage,
        "duration_ms": round(duration_ms, 1) if duration_ms is not None else None,
    }
    logger.log(level, message, extra=extra)


def log_summary(
    logger: logging.Logger,
    processed: int,
    succeeded: int,
    failed: int,
    skipped: int,
    elapsed_s: float,
):
    """Print and log the one-line run summary."""
    msg = (
        f"Processed: {processed} | Succeeded: {succeeded} | "
        f"Failed: {failed} | Skipped (resume): {skipped} | "
        f"Elapsed: {elapsed_s:.1f}s"
    )
    log_event(logger, logging.INFO, msg, stage="summary")


class Timer:
    """Simple context-manager timer returning elapsed milliseconds."""

    def __enter__(self):
        self._start = time.perf_counter()
        return self

    def __exit__(self, *exc):
        self.elapsed_ms = (time.perf_counter() - self._start) * 1000

    @property
    def ms(self) -> float:
        return self.elapsed_ms
