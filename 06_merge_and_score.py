#!/usr/bin/env python3
"""
06_merge_and_score.py — Merge all pipeline outputs and compute SCH-Score.

Merges: metadata.csv, sbom_results.csv, scorecard_results.csv,
        vuln_results.csv, provenance_results.csv
Joins:  sample_group_a.csv, sample_group_b.csv (for group label)
Computes: Normalized SCH-Score per package.

SCH-Score formula (see SCORING.md for full documentation):
  SCH = 0.35 * norm_scorecard
      + 0.30 * (1 - norm_vuln_density)
      + 0.20 * sbom_completeness_ratio
      + 0.15 * provenance_present

where:
  norm_scorecard     = min-max normalized aggregate_score across full dataset
  norm_vuln_density  = min-max normalized vuln_density across full dataset
  sbom_completeness_ratio = 1 - (unresolved_component_count / component_count)
                            (0 if component_count == 0)
  provenance_present = 1.0 if slsa_verifier_result == "pass" else 0.0

Writes: data/master_dataset.csv
Also:   Updates config.yaml with pipeline_run_utc timestamp
"""

import logging
import time
from datetime import datetime, timezone

import pandas as pd
import yaml

from utils.common import (
    base_argparser,
    resolve_output_dir,
    effective_limit,
    DATA_DIR,
    PROJECT_ROOT,
)
from utils.logging_setup import setup_logger, log_event, log_summary

SCRIPT_NAME = "06_merge_and_score"
logger = setup_logger(SCRIPT_NAME)


def min_max_normalize(series: pd.Series) -> pd.Series:
    """Min-max normalize a numeric series to [0, 1]."""
    smin = series.min()
    smax = series.max()
    if smax == smin:
        return pd.Series(0.5, index=series.index)
    return (series - smin) / (smax - smin)


def compute_sch_score(row: pd.Series) -> float:
    """
    Compute the SCH-Score for a single row.

    SCH = 0.35 * norm_scorecard
        + 0.30 * (1 - norm_vuln_density)
        + 0.20 * sbom_completeness_ratio
        + 0.15 * provenance_present
    """
    norm_sc = row.get("norm_scorecard", 0.0)
    norm_vd = row.get("norm_vuln_density", 0.0)
    sbom_cr = row.get("sbom_completeness_ratio", 0.0)
    prov = row.get("provenance_present", 0.0)

    return (
        0.35 * norm_sc
        + 0.30 * (1 - norm_vd)
        + 0.20 * sbom_cr
        + 0.15 * prov
    )


def print_final_summary(df: pd.DataFrame):
    """Print the final data completeness table for the Methodology section."""
    print("\n" + "=" * 72)
    print("FINAL PIPELINE SUMMARY — Data Completeness")
    print("=" * 72)

    stages = {
        "Metadata":    "metadata_status",
        "SBOM":        "sbom_status",
        "Scorecard":   "scorecard_status",
        "Vuln Lookup": "vuln_status",
        "Provenance":  "provenance_status",
    }

    # Create renamed status columns for easier lookup
    # The merge creates columns like status_x, status_y etc.
    # We'll use a simpler approach: check which status columns exist

    for group_label in ["A", "B"]:
        group_df = df[df["group"] == group_label]
        n = len(group_df)
        print(f"\nGroup {group_label}: {n} packages")
        print(f"  {'Stage':<15} {'Success':>8} {'Failed':>8} {'%':>8}")
        print(f"  {'-'*15} {'-'*8} {'-'*8} {'-'*8}")

        # Check overall status (packages that made it to final merge)
        print(f"  {'In final merge':<15} {n:>8} {'—':>8} {'100.0%':>8}")

        # Check SCH-Score distribution
        valid_sch = group_df["sch_score"].dropna()
        if len(valid_sch) > 0:
            print(f"\n  SCH-Score: mean={valid_sch.mean():.3f}, "
                  f"median={valid_sch.median():.3f}, "
                  f"std={valid_sch.std():.3f}")

    print("\n" + "=" * 72)


def main():
    parser = base_argparser("Merge all pipeline outputs and compute SCH-Score.")
    args = parser.parse_args()

    out_dir = resolve_output_dir(args.dry_run)
    start_time = time.time()

    # Load sample files for group labels
    sample_dfs = []
    for fname in ("sample_group_a.csv", "sample_group_b.csv"):
        path = out_dir / fname
        if path.exists():
            df = pd.read_csv(path, dtype=str)
            sample_dfs.append(df)

    if not sample_dfs:
        logger.error("No sample files found.")
        return

    samples = pd.concat(sample_dfs, ignore_index=True)
    samples = samples[["package_id", "name", "ecosystem", "github_url", "group"]].copy()

    log_event(logger, logging.INFO,
              f"Loaded {len(samples)} packages from sample files", stage="load")

    # Load stage outputs
    stage_files = {
        "metadata": out_dir / "metadata.csv",
        "sbom": out_dir / "sbom_results.csv",
        "scorecard": out_dir / "scorecard_results.csv",
        "vuln": out_dir / "vuln_results.csv",
        "provenance": out_dir / "provenance_results.csv",
    }

    stage_dfs = {}
    for name, path in stage_files.items():
        if path.exists():
            stage_dfs[name] = pd.read_csv(path, dtype=str)
            log_event(logger, logging.INFO,
                      f"Loaded {name}: {len(stage_dfs[name])} rows", stage="load")
        else:
            log_event(logger, logging.WARNING,
                      f"Missing stage output: {path}", stage="load")
            stage_dfs[name] = pd.DataFrame(columns=["package_id"])

    # Inner merge all stage outputs on package_id
    merged = stage_dfs["metadata"]
    for name in ["sbom", "scorecard", "vuln", "provenance"]:
        suffix = f"_{name}"
        merged = merged.merge(
            stage_dfs[name],
            on="package_id",
            how="inner",
            suffixes=("", suffix),
        )

    log_event(logger, logging.INFO,
              f"Inner merge result: {len(merged)} rows", stage="merge")

    # Left-join sample data for group/name/ecosystem
    merged = merged.merge(samples, on="package_id", how="left", suffixes=("", "_sample"))

    # Convert numeric columns
    numeric_cols = [
        "aggregate_score", "vuln_density", "component_count",
        "unresolved_component_count",
    ]
    for col in numeric_cols:
        if col in merged.columns:
            merged[col] = pd.to_numeric(merged[col], errors="coerce")

    # Compute derived metrics
    # sbom_completeness_ratio = 1 - (unresolved / total), default 0 if total == 0
    merged["sbom_completeness_ratio"] = merged.apply(
        lambda r: (
            1 - (r["unresolved_component_count"] / r["component_count"])
            if pd.notna(r.get("component_count")) and r["component_count"] > 0
            else 0.0
        ),
        axis=1,
    )

    # provenance_present: 1.0 if slsa_verifier_result == "pass" else 0.0
    merged["provenance_present"] = merged["slsa_verifier_result"].apply(
        lambda x: 1.0 if str(x).strip().lower() == "pass" else 0.0
    )

    # Min-max normalize aggregate_score and vuln_density
    merged["norm_scorecard"] = min_max_normalize(
        merged["aggregate_score"].fillna(0)
    )
    merged["norm_vuln_density"] = min_max_normalize(
        merged["vuln_density"].fillna(0)
    )

    # Compute SCH-Score
    merged["sch_score"] = merged.apply(compute_sch_score, axis=1)

    # Write master dataset
    output_path = out_dir / "master_dataset.csv"
    merged.to_csv(output_path, index=False, encoding="utf-8")
    log_event(logger, logging.INFO,
              f"Master dataset written: {len(merged)} rows -> {output_path}",
              stage="output")

    # Update config.yaml with run timestamp
    config_path = PROJECT_ROOT / "config.yaml"
    if config_path.exists():
        try:
            with open(config_path, "r") as f:
                config = yaml.safe_load(f) or {}
            config["pipeline_run_utc"] = datetime.now(timezone.utc).isoformat()
            with open(config_path, "w") as f:
                yaml.dump(config, f, default_flow_style=False)
            log_event(logger, logging.INFO,
                      "Updated config.yaml with pipeline_run_utc", stage="config")
        except Exception as e:
            log_event(logger, logging.WARNING,
                      f"Failed to update config.yaml: {e}", stage="config")

    # Print final summary
    print_final_summary(merged)

    elapsed = time.time() - start_time
    log_summary(logger, len(merged), len(merged), 0, 0, elapsed)


if __name__ == "__main__":
    main()
