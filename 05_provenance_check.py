#!/usr/bin/env python3
"""
05_provenance_check.py — Check SLSA provenance for each package.

For each package with a GitHub URL:
  1. GET /repos/{owner}/{repo}/releases/latest
  2. Scan assets for provenance patterns (*.intoto.jsonl, multiple.intoto.jsonl, *.sigstore)
  3. If found, download provenance + artifact, run slsa-verifier verify-artifact
  4. Record result: pass/fail/error/not_applicable

Reads:  data/sample_group_a.csv, data/sample_group_b.csv
Writes: data/provenance_results.csv
"""

import logging
import os
import re
import shutil
import tempfile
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
from utils.retry import RetryExhaustedError
from utils.github_client import GitHubClient
from utils.csv_helpers import load_existing_ids, append_row, read_sample
from utils.cli_runner import run_cli

SCRIPT_NAME = "05_provenance_check"
OUTPUT_COLS = [
    "package_id", "has_release", "provenance_asset_found",
    "slsa_verifier_result", "status", "failure_reason",
]

# Patterns for provenance assets
PROVENANCE_PATTERNS = [
    re.compile(r".*\.intoto\.jsonl$", re.IGNORECASE),
    re.compile(r"^multiple\.intoto\.jsonl$", re.IGNORECASE),
    re.compile(r".*\.sigstore$", re.IGNORECASE),
    re.compile(r".*\.sigstore\.json$", re.IGNORECASE),
]

logger = setup_logger(SCRIPT_NAME)


def find_provenance_asset(assets: list[dict]) -> dict | None:
    """Find a provenance asset among release assets."""
    for asset in assets:
        name = asset.get("name", "")
        for pattern in PROVENANCE_PATTERNS:
            if pattern.match(name):
                return asset
    return None


def find_artifact_for_provenance(
    assets: list[dict], provenance_name: str
) -> dict | None:
    """
    Find the release artifact that corresponds to the provenance file.
    Convention: if provenance is 'foo.intoto.jsonl', the artifact is 'foo'.
    If it's 'multiple.intoto.jsonl', pick the first non-provenance asset.
    """
    # Strip provenance suffixes to find base name
    base = provenance_name
    for suffix in (".intoto.jsonl", ".sigstore", ".sigstore.json"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break

    # Look for exact match
    for asset in assets:
        name = asset.get("name", "")
        if name == base:
            return asset

    # For 'multiple.intoto.jsonl', find any non-provenance asset
    if base == "multiple" or base == "":
        for asset in assets:
            name = asset.get("name", "")
            is_prov = any(p.match(name) for p in PROVENANCE_PATTERNS)
            if not is_prov and not name.endswith(".sha256"):
                return asset

    return None


def process_package(row: dict, gh: GitHubClient) -> dict:
    """Check SLSA provenance for a single package."""
    package_id = row["package_id"]
    github_url = row.get("github_url", "")

    parsed = parse_owner_repo(github_url)
    if not parsed:
        return {
            "package_id": package_id,
            "has_release": False,
            "provenance_asset_found": False,
            "slsa_verifier_result": "not_applicable",
            "status": "failed",
            "failure_reason": f"Cannot parse GitHub URL: {github_url}",
        }

    owner, repo = parsed

    # Step 1: Get latest release
    try:
        release = gh.get_latest_release(owner, repo)
    except RetryExhaustedError as e:
        return {
            "package_id": package_id,
            "has_release": False,
            "provenance_asset_found": False,
            "slsa_verifier_result": "not_applicable",
            "status": "failed",
            "failure_reason": f"GitHub API error: {e.last_exception}",
        }
    except Exception as e:
        return {
            "package_id": package_id,
            "has_release": False,
            "provenance_asset_found": False,
            "slsa_verifier_result": "not_applicable",
            "status": "failed",
            "failure_reason": str(e)[:200],
        }

    if release is None:
        return {
            "package_id": package_id,
            "has_release": False,
            "provenance_asset_found": False,
            "slsa_verifier_result": "not_applicable",
            "status": "success",
            "failure_reason": "",
        }

    assets = release.get("assets", [])
    provenance_asset = find_provenance_asset(assets)

    if provenance_asset is None:
        return {
            "package_id": package_id,
            "has_release": True,
            "provenance_asset_found": False,
            "slsa_verifier_result": "not_applicable",
            "status": "success",
            "failure_reason": "",
        }

    # Step 2: Find corresponding artifact
    artifact_asset = find_artifact_for_provenance(assets, provenance_asset["name"])
    if artifact_asset is None:
        return {
            "package_id": package_id,
            "has_release": True,
            "provenance_asset_found": True,
            "slsa_verifier_result": "error",
            "status": "success",
            "failure_reason": "No matching artifact found for provenance",
        }

    # Step 3: Download and verify
    tmp_dir = tempfile.mkdtemp(prefix=f"prov_{package_id}_")
    try:
        prov_path = os.path.join(tmp_dir, provenance_asset["name"])
        art_path = os.path.join(tmp_dir, artifact_asset["name"])

        # Download provenance
        prov_url = provenance_asset.get("browser_download_url", "")
        gh.download_asset(prov_url, prov_path)

        # Download artifact
        art_url = artifact_asset.get("browser_download_url", "")
        gh.download_asset(art_url, art_path)

        # Run slsa-verifier
        result = run_cli(
            [
                "slsa-verifier", "verify-artifact",
                art_path,
                "--provenance-path", prov_path,
                "--source-uri", f"github.com/{owner}/{repo}",
            ],
            timeout=120,
        )

        if result.success:
            verifier_result = "pass"
        else:
            verifier_result = "fail"

        return {
            "package_id": package_id,
            "has_release": True,
            "provenance_asset_found": True,
            "slsa_verifier_result": verifier_result,
            "status": "success",
            "failure_reason": "" if result.success else result.stderr[:200],
        }

    except Exception as e:
        return {
            "package_id": package_id,
            "has_release": True,
            "provenance_asset_found": True,
            "slsa_verifier_result": "error",
            "status": "failed",
            "failure_reason": str(e)[:200],
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def main():
    parser = base_argparser("Check SLSA provenance for all sampled packages.")
    args = parser.parse_args()

    limit = effective_limit(args)
    out_dir = resolve_output_dir(args.dry_run)
    output_path = out_dir / "provenance_results.csv"

    # Load samples
    source_dir = out_dir if args.dry_run else DATA_DIR
    samples: list[dict] = []
    for fname in ("sample_group_a.csv", "sample_group_b.csv"):
        path = source_dir / fname
        if path.exists():
            df = read_sample(path)
            samples.extend(df.to_dict("records"))

    if not samples:
        logger.error("No sample data found.")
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

        log_event(logger, logging.INFO,
                  f"Checking provenance for {row.get('name', pkg_id)}...",
                  package_id=pkg_id, stage="provenance")

        with Timer() as t:
            result = process_package(row, gh)

        append_row(output_path, result, OUTPUT_COLS)
        processed += 1

        if result.get("status") == "success":
            succeeded += 1
            log_event(logger, logging.INFO,
                      f"Provenance: release={result['has_release']}, "
                      f"asset={result['provenance_asset_found']}, "
                      f"result={result['slsa_verifier_result']}",
                      package_id=pkg_id, stage="provenance", duration_ms=t.ms)
        else:
            failed += 1
            log_event(logger, logging.WARNING,
                      f"Failed: {result.get('failure_reason', '')}",
                      package_id=pkg_id, stage="provenance", duration_ms=t.ms)

    elapsed = time.time() - start_time
    log_summary(logger, processed, succeeded, failed, skipped, elapsed)


if __name__ == "__main__":
    main()
