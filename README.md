# MCP Supply Chain Hygiene — Empirical Study Pipeline

Automated pipeline for measuring SBOM completeness, OpenSSF Scorecard posture,
known-vulnerability density, and SLSA provenance adoption across MCP servers
(Group A) vs. general-purpose npm/PyPI packages (Group B).

## Prerequisites

### Python
```bash
python3 --version   # Requires 3.11+
pip install -r requirements.txt
```

### External CLI Tools

#### Syft (SBOM Generation)
```bash
# macOS
brew install syft

# Linux / macOS (specific version)
curl -sSfL https://raw.githubusercontent.com/anchore/syft/main/install.sh | \
  sudo sh -s -- -b /usr/local/bin v1.20.0

# Verify
syft version   # Should show 1.20.0
```

#### OpenSSF Scorecard
```bash
# macOS
brew install scorecard

# From GitHub releases (Linux/macOS)
# Download from: https://github.com/ossf/scorecard/releases/tag/v5.1.1

# Verify
scorecard version   # Should show 5.1.1
```

#### SLSA Verifier
```bash
# Via Go
go install github.com/slsa-framework/slsa-verifier/v2/cli/slsa-verifier@v2.7.1

# macOS
brew install slsa-verifier

# Verify
slsa-verifier version   # Should show 2.7.1
```

### GitHub Token

A **free** GitHub Personal Access Token (classic) with `public_repo` scope:

1. Go to https://github.com/settings/tokens
2. Click "Generate new token (classic)"
3. Select scope: `public_repo`
4. Copy the token

```bash
export GITHUB_TOKEN="ghp_your_token_here"
```

> The token is used by both the pipeline scripts (GitHub REST API) and the
> `scorecard` CLI. The free tier provides 5,000 requests/hour for authenticated calls.

## Pipeline Execution

### Quick Validation (Dry Run)

Process only 5 items per script, write to `dryrun_output/`:

```bash
python 00_sample_construction.py --dry-run
python 01_metadata_collection.py --dry-run
python 02_sbom_generation.py     --dry-run
python 03_scorecard_scan.py      --dry-run
python 04_vulnerability_lookup.py --dry-run
python 05_provenance_check.py    --dry-run
python 06_merge_and_score.py     --dry-run
```

### Full Run

```bash
# Stage 0: Build samples (pass 1 — flat Group B)
python 00_sample_construction.py

# Stage 1: Collect GitHub metadata
python 01_metadata_collection.py

# Stage 0 pass 2: Re-stratify Group B to match Group A's age distribution
python 00_sample_construction.py --pass2

# Re-run metadata for any new Group B packages
python 01_metadata_collection.py --resume

# Stage 2: Generate SBOMs (disk-intensive — clones repos)
python 02_sbom_generation.py

# Stage 3: Run Scorecard (slow — ~30s per package)
python 03_scorecard_scan.py

# Stage 4: Vulnerability lookup
python 04_vulnerability_lookup.py

# Stage 5: Provenance check
python 05_provenance_check.py

# Stage 6: Merge and score
python 06_merge_and_score.py
```

### Resume After Interruption

Every script supports `--resume` to skip already-processed items:

```bash
python 02_sbom_generation.py --resume
python 03_scorecard_scan.py --resume
```

### Limit Processing

Cap the number of items processed in a single invocation:

```bash
python 01_metadata_collection.py --limit 50
```

## Output Files

| File | Description |
|------|-------------|
| `data/sample_group_a.csv` | 300 MCP server packages |
| `data/sample_group_b.csv` | 300 baseline packages |
| `data/metadata.csv` | GitHub metadata (stars, forks, age, etc.) |
| `data/sbom_results.csv` | SBOM metrics per package |
| `data/sbom_raw/<id>.json` | Full CycloneDX SBOM JSONs |
| `data/scorecard_results.csv` | OpenSSF Scorecard scores (18 checks) |
| `data/vuln_results.csv` | Vulnerability counts and density |
| `data/provenance_results.csv` | SLSA provenance check results |
| `data/master_dataset.csv` | **Final merged dataset with SCH-Score** |
| `logs/<script>.jsonl` | Structured JSON-lines logs |

## Scoring

See [SCORING.md](SCORING.md) for the full SCH-Score formula and weight rationale.

## Logging

Each script writes structured JSON-lines logs to `logs/<script_name>.jsonl`.
Each log line contains:
```json
{
  "timestamp_utc": "2026-06-29T12:00:00+00:00",
  "level": "INFO",
  "package_id": "abc123def456",
  "stage": "sbom",
  "message": "SBOM generated: 42 components",
  "duration_ms": 1234.5
}
```

After each script finishes, a one-line summary is printed:
```
Processed: 300 | Succeeded: 285 | Failed: 15 | Skipped (resume): 0 | Elapsed: 1234.5s
```

## Reproducibility

- All Python dependencies are pinned in `requirements.txt`
- CLI tool versions are recorded in `config.yaml`
- The pipeline run timestamp is written to `config.yaml` by `06_merge_and_score.py`
- Scorecard and vulnerability data are time-sensitive — results may differ on subsequent runs
