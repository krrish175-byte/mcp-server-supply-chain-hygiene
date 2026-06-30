#!/usr/bin/env python3
"""
03_scorecard_scan.py — Run OpenSSF Scorecard against every package.

Requires: scorecard CLI installed, GITHUB_TOKEN env var set.
Runs:     scorecard --repo=github.com/{owner}/{repo} --format=json

Reads:  data/sample_group_a.csv, data/sample_group_b.csv
Writes: data/scorecard_results.csv
"""

import json
import logging
import os
import time

import pandas as pd

from utils.common import (
    base_argparser,
    resolve_output_dir,
    effective_limit,
    parse_owner_repo,
    DATA_DIR,
)
from utils.logging_setup import setup_logger, log_event, log_summary, Timer
from utils.csv_helpers import load_existing_ids, append_row, read_sample
from utils.cli_runner import run_cli

SCRIPT_NAME = "03_scorecard_scan"

# All 18 standard Scorecard checks as of v5.x
SCORECARD_CHECKS = [
    "Binary-Artifacts",
    "Branch-Protection",
    "CI-Tests",
    "CII-Best-Practices",
    "Code-Review",
    "Contributors",
    "Dangerous-Workflow",
    "Dependency-Update-Tool",
    "Fuzzing",
    "License",
    "Maintained",
    "Packaging",
    "Pinned-Dependencies",
    "SAST",
    "Security-Policy",
    "Signed-Releases",
    "Token-Permissions",
    "Vulnerabilities",
]

OUTPUT_COLS = (
    ["package_id", "aggregate_score"]
    + [f"check_{c}" for c in SCORECARD_CHECKS]
    + ["status", "failure_reason"]
)

logger = setup_logger(SCRIPT_NAME)


def run_scorecard(owner: str, repo: str) -> dict:
    """Run scorecard CLI and parse the JSON output."""
    result = run_cli(
        [
            "scorecard",
            f"--repo=github.com/{owner}/{repo}",
            "--format=json",
        ],
        timeout=300,
        env={"GITHUB_TOKEN": os.environ.get("GITHUB_TOKEN", "")},
    )

    if not result.success:
        raise RuntimeError(f"scorecard exit {result.returncode}: {result.stderr[:300]}")

    # Parse JSON output
    data = json.loads(result.stdout)
    return data


def process_package(row: dict) -> dict:
    """Run Scorecard for a single package."""
    package_id = row["package_id"]
    github_url = row.get("github_url", "")

    parsed = parse_owner_repo(github_url)
    if not parsed:
        result = {"package_id": package_id, "aggregate_score": "",
                  "status": "failed",
                  "failure_reason": f"Cannot parse GitHub URL: {github_url}"}
        for c in SCORECARD_CHECKS:
            result[f"check_{c}"] = ""
        return result

    owner, repo = parsed

    try:
        data = run_scorecard(owner, repo)
    except Exception as e:
        result = {"package_id": package_id, "aggregate_score": "",
                  "status": "failed", "failure_reason": str(e)[:300]}
        for c in SCORECARD_CHECKS:
            result[f"check_{c}"] = ""
        return result

    # Extract aggregate score
    aggregate = data.get("score", data.get("aggregate_score", ""))

    # Extract individual check scores
    checks_data = data.get("checks", [])
    check_map = {}
    for check in checks_data:
        name = check.get("name", "")
        score = check.get("score", "")
        check_map[name] = score

    result = {
        "package_id": package_id,
        "aggregate_score": aggregate,
        "status": "success",
        "failure_reason": "",
    }
    for c in SCORECARD_CHECKS:
        result[f"check_{c}"] = check_map.get(c, "")

    return result


def main():
    parser = base_argparser("Run OpenSSF Scorecard for all sampled packages.")
    args = parser.parse_args()

    # Check GITHUB_TOKEN
    if not os.environ.get("GITHUB_TOKEN"):
        logger.warning(
            "GITHUB_TOKEN not set. Scorecard may fail or be severely rate-limited."
        )

    limit = effective_limit(args)
    out_dir = resolve_output_dir(args.dry_run)
    output_path = out_dir / "scorecard_results.csv"

    # Load samples
    source_dir = out_dir if args.dry_run else DATA_DIR
    samples: list[dict] = []
    for fname in ("sample_group_a.csv", "sample_group_b.csv"):
        path = source_dir / fname
        if path.exists():
            df = read_sample(path)
            samples.extend(df.to_dict("records"))

    if not samples:
        logger.error("No sample data found. Run 00_sample_construction.py first.")
        return

    # Resume support
    existing_ids = set()
    if args.resume:
        existing_ids = load_existing_ids(output_path)
        log_event(logger, logging.INFO,
                  f"Resume: {len(existing_ids)} already processed", stage="resume")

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

        log_event(logger, logging.INFO,
                  f"Running scorecard for {row.get('name', pkg_id)}...",
                  package_id=pkg_id, stage="scorecard")

        with Timer() as t:
            result = process_package(row)

        append_row(output_path, result, OUTPUT_COLS)
        processed += 1

        if result.get("status") == "success":
            succeeded += 1
            log_event(logger, logging.INFO,
                      f"Scorecard complete: aggregate={result['aggregate_score']}",
                      package_id=pkg_id, stage="scorecard", duration_ms=t.ms)
        else:
            failed += 1
            log_event(logger, logging.WARNING,
                      f"Failed: {result.get('failure_reason', '')}",
                      package_id=pkg_id, stage="scorecard", duration_ms=t.ms)

    elapsed = time.time() - start_time
    log_summary(logger, processed, succeeded, failed, skipped, elapsed)


if __name__ == "__main__":
    main()
