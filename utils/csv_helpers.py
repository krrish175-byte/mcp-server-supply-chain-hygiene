"""
Resume-aware CSV I/O helpers.

All CSVs: UTF-8, comma-delimited, header row, pandas-readable.
"""

import csv
import os
from pathlib import Path

import pandas as pd


def load_existing_ids(csv_path: Path | str, key_col: str = "package_id") -> set[str]:
    """
    Return the set of already-processed IDs from an existing CSV.
    Returns empty set if the file doesn't exist.
    """
    csv_path = Path(csv_path)
    if not csv_path.exists() or csv_path.stat().st_size == 0:
        return set()
    try:
        df = pd.read_csv(csv_path, usecols=[key_col], dtype=str)
        return set(df[key_col].dropna())
    except Exception:
        return set()


def append_row(csv_path: Path | str, row_dict: dict, fieldnames: list[str]) -> None:
    """
    Atomically append a single row to a CSV file.
    Creates the file with a header row if it doesn't exist.
    """
    csv_path = Path(csv_path)
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    file_exists = csv_path.exists() and csv_path.stat().st_size > 0

    with open(csv_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        if not file_exists:
            writer.writeheader()
        writer.writerow(row_dict)


def append_rows(csv_path: Path | str, rows: list[dict], fieldnames: list[str]) -> None:
    """Append multiple rows at once."""
    for row in rows:
        append_row(csv_path, row, fieldnames)


def read_sample(csv_path: Path | str) -> pd.DataFrame:
    """Load a sample CSV into a DataFrame."""
    return pd.read_csv(csv_path, dtype=str, encoding="utf-8")


def write_full_csv(
    csv_path: Path | str, rows: list[dict], fieldnames: list[str]
) -> None:
    """Write a complete CSV from scratch (used by 00 and 06)."""
    csv_path = Path(csv_path)
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
