#!/usr/bin/env python3
"""
01_metadata_collection.py — Collect GitHub metadata for every package in both samples.

Reads: data/sample_group_a.csv, data/sample_group_b.csv
Writes: data/metadata.csv

For each package:
  - GET /repos/{owner}/{repo}  → stars, forks, open_issues, license, created_at, pushed_at
  - GET /repos/{owner}/{repo}/contributors?per_page=1&anon=true → contributor count via Link header
"""

import logging
import time
from datetime import datetime, timezone

import pandas as pd

from utils.common import (
    base_argparser,
    resolve_output_dir,
    effective_limit,
    parse_owner_repo,
    DATA_DIR,
)
from utils.logging_setup import setup_logger, log_event, log_summary, Timer
from utils.retry import RetryExhaustedError
from utils.github_client import GitHubClient
from utils.csv_helpers import load_existing_ids, append_row, read_sample

SCRIPT_NAME = "01_metadata_collection"
OUTPUT_COLS = [
    "package_id", "stars", "forks", "open_issues",
    "days_since_last_commit", "contributor_count", "license_spdx",
    "created_at_iso", "status", "failure_reason",
]

logger = setup_logger(SCRIPT_NAME)


def collect_metadata(gh: GitHubClient, row: dict) -> dict:
    """Collect metadata for a single package from GitHub API."""
    package_id = row["package_id"]
    github_url = row.get("github_url", "")

    parsed = parse_owner_repo(github_url)
    if not parsed:
        return {
            "package_id": package_id,
            "status": "failed",
            "failure_reason": f"Cannot parse GitHub URL: {github_url}",
        }

    owner, repo = parsed

    try:
        repo_data = gh.get_repo(owner, repo)
    except RetryExhaustedError as e:
        return {
            "package_id": package_id,
            "status": "failed",
            "failure_reason": f"GitHub API error: {e.last_exception}",
        }
    except Exception as e:
        return {
            "package_id": package_id,
            "status": "failed",
            "failure_reason": str(e),
        }

    # Extract fields
    stars = repo_data.get("stargazers_count", 0)
    forks = repo_data.get("forks_count", 0)
    open_issues = repo_data.get("open_issues_count", 0)
    license_info = repo_data.get("license") or {}
    license_spdx = license_info.get("spdx_id", "NONE")
    created_at = repo_data.get("created_at", "")
    pushed_at = repo_data.get("pushed_at", "")

    # Compute days since last commit
    days_since = ""
    if pushed_at:
        try:
            pushed_dt = datetime.fromisoformat(pushed_at.replace("Z", "+00:00"))
            days_since = (datetime.now(timezone.utc) - pushed_dt).days
        except Exception:
            pass

    # Contributor count
    try:
        contrib_count = gh.get_contributor_count(owner, repo)
    except Exception:
        contrib_count = ""

    return {
        "package_id": package_id,
        "stars": stars,
        "forks": forks,
        "open_issues": open_issues,
        "days_since_last_commit": days_since,
        "contributor_count": contrib_count,
        "license_spdx": license_spdx,
        "created_at_iso": created_at,
        "status": "success",
        "failure_reason": "",
    }


def main():
    parser = base_argparser("Collect GitHub metadata for all sampled packages.")
    args = parser.parse_args()

    limit = effective_limit(args)
    out_dir = resolve_output_dir(args.dry_run)
    output_path = out_dir / "metadata.csv"

    # Load samples
    source_dir = out_dir if args.dry_run else DATA_DIR
    samples: list[dict] = []
    for fname in ("sample_group_a.csv", "sample_group_b.csv"):
        path = source_dir / fname
        if path.exists():
            df = read_sample(path)
            samples.extend(df.to_dict("records"))
        else:
            log_event(logger, logging.WARNING, f"Sample file not found: {path}",
                      stage="load")

    if not samples:
        logger.error("No sample data found. Run 00_sample_construction.py first.")
        return

    # Resume support
    existing_ids = set()
    if args.resume:
        existing_ids = load_existing_ids(output_path)
        log_event(logger, logging.INFO,
                  f"Resume: {len(existing_ids)} already processed", stage="resume")

    gh = GitHubClient()
    start_time = time.time()
    processed = 0
    succeeded = 0
    failed = 0
    skipped = 0

    for row in samples:
        pkg_id = row.get("package_id", "")

        if pkg_id in existing_ids:
            skipped += 1
            continue

        if limit is not None and processed >= limit:
            break

        with Timer() as t:
            result = collect_metadata(gh, row)

        append_row(output_path, result, OUTPUT_COLS)
        processed += 1

        if result.get("status") == "success":
            succeeded += 1
            log_event(logger, logging.INFO,
                      f"Collected metadata for {row.get('name', pkg_id)}",
                      package_id=pkg_id, stage="collect", duration_ms=t.ms)
        else:
            failed += 1
            log_event(logger, logging.WARNING,
                      f"Failed: {result.get('failure_reason', '')}",
                      package_id=pkg_id, stage="collect", duration_ms=t.ms)

    elapsed = time.time() - start_time
    log_summary(logger, processed, succeeded, failed, skipped, elapsed)


if __name__ == "__main__":
    main()
