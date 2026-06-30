"""
Shared constants, package ID generation, URL normalization, and CLI argument parsing.
"""

import argparse
import hashlib
import os
import re
from pathlib import Path
from urllib.parse import urlparse

# ---------------------------------------------------------------------------
# Path constants
# ---------------------------------------------------------------------------
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
SBOM_RAW_DIR = DATA_DIR / "sbom_raw"
LOGS_DIR = PROJECT_ROOT / "logs"
DRYRUN_DIR = PROJECT_ROOT / "dryrun_output"

# Ensure critical directories exist
for _d in (DATA_DIR, SBOM_RAW_DIR, LOGS_DIR):
    _d.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# Package ID generation
# ---------------------------------------------------------------------------
def generate_package_id(name: str, ecosystem: str) -> str:
    """
    Stable, deterministic identifier for a package.
    SHA-256 of 'ecosystem_lower:name_lower', truncated to 16 hex chars.
    """
    canonical = f"{ecosystem.lower()}:{name.lower()}"
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# GitHub URL normalization
# ---------------------------------------------------------------------------
_GH_RE = re.compile(
    r"(?:https?://)?(?:www\.)?github\.com/([^/]+)/([^/#?]+)", re.IGNORECASE
)


def normalize_github_url(url: str | None) -> str | None:
    """
    Normalize a GitHub URL to canonical form:
      https://github.com/{owner}/{repo}
    Returns None if the URL cannot be parsed as a GitHub repo.
    """
    if not url:
        return None
    m = _GH_RE.search(url)
    if not m:
        return None
    owner = m.group(1).lower()
    repo = m.group(2).lower().removesuffix(".git")
    return f"https://github.com/{owner}/{repo}"


def parse_owner_repo(github_url: str) -> tuple[str, str] | None:
    """Extract (owner, repo) from a normalized GitHub URL."""
    m = _GH_RE.search(github_url)
    if not m:
        return None
    return m.group(1), m.group(2).removesuffix(".git")


# ---------------------------------------------------------------------------
# CLI argument parsing
# ---------------------------------------------------------------------------
def base_argparser(description: str) -> argparse.ArgumentParser:
    """
    Return an ArgumentParser pre-loaded with the three mandatory flags:
      --dry-run   Process only 5 items, write to dryrun_output/
      --resume    Skip items already in the output file
      --limit N   Cap the number of items processed
    """
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Process only 5 items end-to-end; write to dryrun_output/ folder.",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        default=False,
        help="Skip items already present (by package_id) in the output file.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Cap the number of items processed in this invocation.",
    )
    return parser


def resolve_output_dir(dry_run: bool) -> Path:
    """Return the appropriate output directory based on --dry-run flag."""
    d = DRYRUN_DIR if dry_run else DATA_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def effective_limit(args) -> int | None:
    """Return the effective item limit, respecting --dry-run (forces 5)."""
    if args.dry_run:
        return 5
    return args.limit
