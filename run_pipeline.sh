#!/bin/bash
set -e

# Check if GITHUB_TOKEN is set
if [ -z "$GITHUB_TOKEN" ]; then
  echo "Error: GITHUB_TOKEN environment variable is not set."
  echo "Please export it before running: export GITHUB_TOKEN=\"your_token\""
  exit 1
fi

echo "Starting full MCP Supply Chain Hygiene pipeline..."

# Activate virtual environment
source .venv/bin/activate

echo "[1/9] Stage 0: Build samples (pass 1 — flat Group B)"
python 00_sample_construction.py

echo "[2/9] Stage 1: Collect GitHub metadata (Group A + initial Group B)"
python 01_metadata_collection.py

echo "[3/9] Stage 0 (pass 2): Re-stratify Group B to match Group A's age distribution"
python 00_sample_construction.py --pass2

echo "[4/9] Stage 1 (resume): Re-run metadata for newly swapped Group B packages"
python 01_metadata_collection.py --resume

echo "[5/9] Stage 2: Generate SBOMs (Disk intensive)"
python 02_sbom_generation.py

echo "[6/9] Stage 3: Run OpenSSF Scorecard (Network intensive)"
python 03_scorecard_scan.py

echo "[7/9] Stage 4: Vulnerability lookup via OSV.dev"
python 04_vulnerability_lookup.py

echo "[8/9] Stage 5: SLSA Provenance check"
python 05_provenance_check.py

echo "[9/9] Stage 6: Merge, Score, and Generate Master Dataset"
python 06_merge_and_score.py

echo "Pipeline execution completed successfully!"
