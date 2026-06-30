#!/usr/bin/env python3
"""
02_sbom_generation.py — Generate SBOMs for every package using Syft.

For each package:
  1. git clone --depth 1 into a temp dir
  2. Scan for manifest files (package-lock.json, requirements.txt, etc.)
  3. Run syft dir:<path> -o cyclonedx-json=<output>
  4. Parse the CycloneDX JSON for metrics
  5. Save raw SBOM to data/sbom_raw/<package_id>.json
  6. Delete the cloned repo

Reads: data/sample_group_a.csv, data/sample_group_b.csv
Writes: data/sbom_results.csv, data/sbom_raw/<package_id>.json
"""

import json
import logging
import os
import shutil
import tempfile
import time
from pathlib import Path

import pandas as pd

from utils.common import (
    base_argparser,
    resolve_output_dir,
    effective_limit,
    DATA_DIR,
    SBOM_RAW_DIR,
)
from utils.logging_setup import setup_logger, log_event, log_summary, Timer
from utils.retry import RetryExhaustedError
from utils.csv_helpers import load_existing_ids, append_row, read_sample
from utils.cli_runner import run_cli

SCRIPT_NAME = "02_sbom_generation"
OUTPUT_COLS = [
    "package_id", "syft_success", "component_count",
    "unresolved_component_count", "manifest_types_detected",
    "direct_count", "transitive_count", "status", "failure_reason",
]

MANIFEST_FILES = [
    "package-lock.json", "package.json", "requirements.txt",
    "pyproject.toml", "poetry.lock", "Pipfile.lock",
]

logger = setup_logger(SCRIPT_NAME)


def find_manifests(repo_path: str) -> list[str]:
    """Walk the repo tree and find which manifest files are present."""
    found = []
    for root, dirs, files in os.walk(repo_path):
        # Skip hidden dirs and node_modules
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "node_modules"]
        for f in files:
            if f in MANIFEST_FILES and f not in found:
                found.append(f)
    return sorted(found)


def parse_cyclonedx(sbom_path: str) -> dict:
    """
    Parse a CycloneDX JSON file and extract component metrics.

    Returns dict with:
      component_count, unresolved_component_count, direct_count, transitive_count
    """
    with open(sbom_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    components = data.get("components", [])
    total = len(components)
    unresolved = 0
    direct = 0
    transitive = 0

    for comp in components:
        version = comp.get("version", "")
        if not version or version.lower() in ("unknown", ""):
            unresolved += 1

        # CycloneDX scope: "required" = direct, "optional" = transitive
        # If scope is missing, it's ambiguous — count separately
        scope = comp.get("scope", "")
        if scope == "required":
            direct += 1
        elif scope == "optional":
            transitive += 1
        # else: unscoped — contributes to total but not direct/transitive

    return {
        "component_count": total,
        "unresolved_component_count": unresolved,
        "direct_count": direct,
        "transitive_count": transitive,
    }


def process_package(row: dict, out_dir: Path, dry_run: bool) -> dict:
    """Generate SBOM for a single package."""
    package_id = row["package_id"]
    github_url = row.get("github_url", "")

    if not github_url:
        return {
            "package_id": package_id,
            "syft_success": False,
            "component_count": 0,
            "unresolved_component_count": 0,
            "manifest_types_detected": "",
            "direct_count": 0,
            "transitive_count": 0,
            "status": "failed",
            "failure_reason": "No GitHub URL",
        }

    # Create temp directory for clone
    tmp_dir = tempfile.mkdtemp(prefix=f"sbom_{package_id}_")
    sbom_output = os.path.join(tmp_dir, "sbom.json")

    try:
        # Step 1: Shallow clone
        clone_result = run_cli(
            ["git", "clone", "--depth", "1", github_url, os.path.join(tmp_dir, "repo")],
            timeout=120,
        )
        repo_path = os.path.join(tmp_dir, "repo")

        if not clone_result.success:
            return {
                "package_id": package_id,
                "syft_success": False,
                "component_count": 0,
                "unresolved_component_count": 0,
                "manifest_types_detected": "",
                "direct_count": 0,
                "transitive_count": 0,
                "status": "failed",
                "failure_reason": f"git clone failed: {clone_result.stderr[:200]}",
            }

        # Step 2: Find manifests
        manifests = find_manifests(repo_path)
        manifest_str = ",".join(manifests)

        # Step 3: Run Syft
        syft_result = run_cli(
            ["syft", f"dir:{repo_path}", "-o", f"cyclonedx-json={sbom_output}"],
            timeout=300,
        )

        if not syft_result.success:
            return {
                "package_id": package_id,
                "syft_success": False,
                "component_count": 0,
                "unresolved_component_count": 0,
                "manifest_types_detected": manifest_str,
                "direct_count": 0,
                "transitive_count": 0,
                "status": "failed",
                "failure_reason": f"syft failed: {syft_result.stderr[:200]}",
            }

        # Step 4: Parse CycloneDX
        metrics = parse_cyclonedx(sbom_output)

        # Step 5: Save raw SBOM
        raw_dir = out_dir / "sbom_raw" if dry_run else SBOM_RAW_DIR
        raw_dir.mkdir(parents=True, exist_ok=True)
        raw_dest = raw_dir / f"{package_id}.json"
        shutil.copy2(sbom_output, raw_dest)

        return {
            "package_id": package_id,
            "syft_success": True,
            **metrics,
            "manifest_types_detected": manifest_str,
            "status": "success",
            "failure_reason": "",
        }

    except Exception as e:
        return {
            "package_id": package_id,
            "syft_success": False,
            "component_count": 0,
            "unresolved_component_count": 0,
            "manifest_types_detected": "",
            "direct_count": 0,
            "transitive_count": 0,
            "status": "failed",
            "failure_reason": str(e)[:200],
        }
    finally:
        # Step 6: Always clean up cloned repo
        shutil.rmtree(tmp_dir, ignore_errors=True)


def main():
    parser = base_argparser("Generate SBOMs for all sampled packages using Syft.")
    args = parser.parse_args()

    limit = effective_limit(args)
    out_dir = resolve_output_dir(args.dry_run)
    output_path = out_dir / "sbom_results.csv"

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
                  f"Processing {row.get('name', pkg_id)}...",
                  package_id=pkg_id, stage="sbom")

        with Timer() as t:
            result = process_package(row, out_dir, args.dry_run)

        append_row(output_path, result, OUTPUT_COLS)
        processed += 1

        if result.get("status") == "success":
            succeeded += 1
            log_event(logger, logging.INFO,
                      f"SBOM generated: {result['component_count']} components",
                      package_id=pkg_id, stage="sbom", duration_ms=t.ms)
        else:
            failed += 1
            log_event(logger, logging.WARNING,
                      f"Failed: {result.get('failure_reason', '')}",
                      package_id=pkg_id, stage="sbom", duration_ms=t.ms)

    elapsed = time.time() - start_time
    log_summary(logger, processed, succeeded, failed, skipped, elapsed)


if __name__ == "__main__":
    main()
