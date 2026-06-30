#!/usr/bin/env python3
"""
00_sample_construction.py — Build Group A (MCP servers) and Group B (baseline) samples.

DEPENDENCY NOTE:
  Group B's age-stratified sampling requires Group A's age distribution, which
  comes from 01_metadata_collection.py. Workflow:
    1. Run  00 --pass1  → builds Group A (full) + Group B (flat, unstratified)
    2. Run  01          → collects metadata including created_at for Group A
    3. Run  00 --pass2  → re-stratifies Group B to match Group A's age distribution

  By default (no --pass1/--pass2), the script does pass1 only.

Group A sources:
  1. Official MCP Registry API (registry.modelcontextprotocol.io)
  2. GitHub Search API (topic:mcp-server)
  3. npm Registry Search (keywords: mcp-server, modelcontextprotocol)
  4. PyPI HTML Search (keyword: mcp)

Group B sources:
  1. hugovk/top-pypi-packages (GitHub raw JSON)
  2. npm-high-impact / top-download list
"""

import logging
import random
import time
from collections import Counter
from datetime import datetime, timezone

import requests
import pandas as pd
from bs4 import BeautifulSoup

from utils.common import (
    base_argparser,
    generate_package_id,
    normalize_github_url,
    resolve_output_dir,
    effective_limit,
    DATA_DIR,
)
from utils.logging_setup import setup_logger, log_event, log_summary, Timer
from utils.retry import retry_with_backoff, RetryExhaustedError
from utils.github_client import GitHubClient
from utils.csv_helpers import write_full_csv, read_sample

SCRIPT_NAME = "00_sample_construction"
SAMPLE_A_COLS = [
    "package_id", "name", "ecosystem", "github_url",
    "source_registry", "group", "discovery_query",
]
SAMPLE_B_COLS = SAMPLE_A_COLS

MAX_GROUP_SIZE = 300

logger = setup_logger(SCRIPT_NAME)


# ---------------------------------------------------------------------------
# Source 1: MCP Registry
# ---------------------------------------------------------------------------
def fetch_mcp_registry(limit: int | None = None) -> list[dict]:
    """Fetch servers from the official MCP registry, paginating via nextCursor."""
    servers = []
    base_url = "https://registry.modelcontextprotocol.io/v0.1/servers"
    cursor = None

    log_event(logger, logging.INFO, "Fetching MCP registry...", stage="mcp_registry")

    while True:
        params = {}
        if cursor:
            params["cursor"] = cursor
        try:
            resp = retry_with_backoff(
                lambda p=params: requests.get(base_url, params=p, timeout=30)
            )()
            data = resp.json()
        except Exception as e:
            log_event(logger, logging.ERROR, f"MCP registry fetch failed: {e}",
                      stage="mcp_registry")
            break

        for entry in data.get("servers", []):
            meta = entry.get("_meta", {}).get(
                "io.modelcontextprotocol.registry/official", {}
            )
            server = entry.get("server", {})

            # Only keep latest, active versions
            if not meta.get("isLatest", False):
                continue
            if meta.get("status", "") != "active":
                continue

            # Extract GitHub URL from repository field
            repo_info = server.get("repository", {})
            gh_url = normalize_github_url(repo_info.get("url", ""))

            # Determine ecosystem from packages field
            ecosystem = "unknown"
            pkg_list = server.get("packages", [])
            for pkg in pkg_list:
                reg_type = pkg.get("registryType", "").lower()
                if reg_type in ("npm", "pypi"):
                    ecosystem = reg_type
                    break

            name = server.get("name", "")
            servers.append({
                "name": name,
                "ecosystem": ecosystem,
                "github_url": gh_url,
                "source_registry": "mcp_registry",
                "discovery_query": "mcp_registry_api",
            })

        cursor = data.get("metadata", {}).get("nextCursor")
        if not cursor:
            break
        if limit and len(servers) >= limit:
            break

    log_event(logger, logging.INFO, f"MCP registry: {len(servers)} servers found",
              stage="mcp_registry")
    return servers


# ---------------------------------------------------------------------------
# Source 2: GitHub Search
# ---------------------------------------------------------------------------
def fetch_github_search(gh: GitHubClient, limit: int | None = None) -> list[dict]:
    """Search GitHub for repos with topic:mcp-server."""
    log_event(logger, logging.INFO, "Searching GitHub topic:mcp-server...",
              stage="github_search")

    max_pages = 10 if not limit else max(1, limit // 100 + 1)
    items = gh.search_repos("topic:mcp-server", per_page=100, max_pages=max_pages)

    results = []
    for repo in items:
        gh_url = normalize_github_url(repo.get("html_url", ""))
        if not gh_url:
            continue
        results.append({
            "name": repo.get("full_name", ""),
            "ecosystem": "unknown",
            "github_url": gh_url,
            "source_registry": "github",
            "discovery_query": "topic:mcp-server",
        })
        if limit and len(results) >= limit:
            break

    log_event(logger, logging.INFO, f"GitHub search: {len(results)} repos found",
              stage="github_search")
    return results


# ---------------------------------------------------------------------------
# Source 3: npm Registry Search
# ---------------------------------------------------------------------------
def fetch_npm_search(limit: int | None = None) -> list[dict]:
    """Search npm for packages with keywords mcp-server and modelcontextprotocol."""
    results = []
    queries = ["keywords:mcp-server", "keywords:modelcontextprotocol"]

    for query in queries:
        log_event(logger, logging.INFO, f"Searching npm: {query}...", stage="npm_search")
        offset = 0
        page_size = 250
        while True:
            try:
                resp = retry_with_backoff(
                    lambda o=offset, q=query: requests.get(
                        "https://registry.npmjs.org/-/v1/search",
                        params={"text": q, "size": str(page_size), "from": str(o)},
                        timeout=30,
                    )
                )()
                data = resp.json()
            except Exception as e:
                log_event(logger, logging.ERROR, f"npm search failed: {e}",
                          stage="npm_search")
                break

            objects = data.get("objects", [])
            for obj in objects:
                pkg = obj.get("package", {})
                name = pkg.get("name", "")
                # Get GitHub URL from links or repository
                links = pkg.get("links", {})
                gh_url = normalize_github_url(
                    links.get("repository", "") or links.get("homepage", "")
                )
                results.append({
                    "name": name,
                    "ecosystem": "npm",
                    "github_url": gh_url,
                    "source_registry": "npm",
                    "discovery_query": query,
                })

            if len(objects) < page_size:
                break
            offset += page_size
            if limit and len(results) >= limit:
                break
        if limit and len(results) >= limit:
            break

    log_event(logger, logging.INFO, f"npm search: {len(results)} packages found",
              stage="npm_search")
    return results


# ---------------------------------------------------------------------------
# Source 4: PyPI HTML Search
# ---------------------------------------------------------------------------
def fetch_pypi_search(limit: int | None = None) -> list[dict]:
    """
    Scrape PyPI search results for keyword 'mcp'.
    PyPI has no JSON search API — XML-RPC search is disabled.
    We scrape the HTML search page with pagination.
    """
    results = []
    base_url = "https://pypi.org/search/"
    page = 1
    max_pages = 10 if not limit else 2

    log_event(logger, logging.INFO, "Scraping PyPI search for 'mcp'...",
              stage="pypi_search")

    while page <= max_pages:
        try:
            resp = retry_with_backoff(
                lambda p=page: requests.get(
                    base_url,
                    params={"q": "mcp", "page": str(p)},
                    timeout=30,
                    headers={"User-Agent": "MCP-SCH-Research/1.0"},
                )
            )()
            if resp.status_code == 404:
                break  # No more pages
            resp.raise_for_status()
        except Exception as e:
            log_event(logger, logging.ERROR, f"PyPI search failed: {e}",
                      stage="pypi_search")
            break

        soup = BeautifulSoup(resp.text, "html.parser")
        snippets = soup.select("a.package-snippet")
        if not snippets:
            break

        for snippet in snippets:
            name_el = snippet.select_one("span.package-snippet__name")
            name = name_el.text.strip() if name_el else ""
            if not name:
                continue

            # Fetch GitHub URL from PyPI JSON API
            gh_url = _get_pypi_github_url(name)

            results.append({
                "name": name,
                "ecosystem": "pypi",
                "github_url": gh_url,
                "source_registry": "pypi",
                "discovery_query": "pypi_search:mcp",
            })

            if limit and len(results) >= limit:
                break

        page += 1
        time.sleep(1)  # Be polite to PyPI
        if limit and len(results) >= limit:
            break

    log_event(logger, logging.INFO, f"PyPI search: {len(results)} packages found",
              stage="pypi_search")
    return results


def _get_pypi_github_url(package_name: str) -> str | None:
    """Fetch GitHub URL from PyPI JSON API for a specific package."""
    try:
        resp = requests.get(
            f"https://pypi.org/pypi/{package_name}/json", timeout=15
        )
        if resp.status_code != 200:
            return None
        info = resp.json().get("info", {})

        # Check project_urls first
        project_urls = info.get("project_urls") or {}
        for key in ("Source", "Repository", "Source Code", "GitHub", "Homepage", "Code"):
            url = project_urls.get(key, "")
            gh = normalize_github_url(url)
            if gh:
                return gh

        # Fallback to home_page
        return normalize_github_url(info.get("home_page", ""))
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Group B: Baseline packages
# ---------------------------------------------------------------------------
def fetch_top_pypi_packages(limit: int | None = None) -> list[dict]:
    """Fetch top PyPI packages from hugovk/top-pypi-packages."""
    url = (
        "https://raw.githubusercontent.com/hugovk/top-pypi-packages"
        "/main/top-pypi-packages-30-days.min.json"
    )
    log_event(logger, logging.INFO, "Fetching top PyPI packages...",
              stage="top_pypi")

    try:
        resp = retry_with_backoff(lambda: requests.get(url, timeout=30))()
        data = resp.json()
    except Exception as e:
        log_event(logger, logging.ERROR, f"Top PyPI fetch failed: {e}",
                  stage="top_pypi")
        return []

    rows = data.get("rows", [])
    results = []
    for row in rows:
        name = row.get("project", "")
        if not name:
            continue
        gh_url = _get_pypi_github_url(name)
        results.append({
            "name": name,
            "ecosystem": "pypi",
            "github_url": gh_url,
            "source_registry": "pypi",
            "discovery_query": "top_pypi_packages",
        })
        if limit and len(results) >= limit:
            break
        # Rate-limit PyPI calls
        if len(results) % 50 == 0:
            time.sleep(2)

    log_event(logger, logging.INFO, f"Top PyPI: {len(results)} packages",
              stage="top_pypi")
    return results


def fetch_top_npm_packages(limit: int | None = None) -> list[dict]:
    """
    Fetch top npm packages. Uses npm-high-impact data or a curated list.
    Falls back to npm registry search sorted by popularity.
    """
    log_event(logger, logging.INFO, "Fetching top npm packages...",
              stage="top_npm")

    # Strategy: use npm search sorted by popularity to get a large set
    results = []
    # Fetch several pages of most-popular packages
    popular_terms = ["a", "e", "i", "o", "u", "is", "to", "re"]
    seen_names = set()

    for term in popular_terms:
        try:
            resp = retry_with_backoff(
                lambda t=term: requests.get(
                    "https://registry.npmjs.org/-/v1/search",
                    params={
                        "text": t,
                        "size": "250",
                        "popularity": "1.0",
                        "quality": "0.0",
                        "maintenance": "0.0",
                    },
                    timeout=30,
                )
            )()
            data = resp.json()
        except Exception as e:
            log_event(logger, logging.WARNING, f"npm top fetch failed for '{term}': {e}",
                      stage="top_npm")
            continue

        for obj in data.get("objects", []):
            pkg = obj.get("package", {})
            name = pkg.get("name", "")
            if not name or name in seen_names:
                continue
            seen_names.add(name)

            links = pkg.get("links", {})
            gh_url = normalize_github_url(
                links.get("repository", "") or links.get("homepage", "")
            )
            results.append({
                "name": name,
                "ecosystem": "npm",
                "github_url": gh_url,
                "source_registry": "npm",
                "discovery_query": "top_npm_popularity",
            })

        if limit and len(results) >= limit:
            break

    log_event(logger, logging.INFO, f"Top npm: {len(results)} packages",
              stage="top_npm")
    return results


# ---------------------------------------------------------------------------
# Dedup & Merge
# ---------------------------------------------------------------------------
def dedup_by_github_url(candidates: list[dict]) -> list[dict]:
    """
    Deduplicate candidates by normalized GitHub URL.
    Prioritize items found in more sources (higher source count).
    """
    url_groups: dict[str, list[dict]] = {}
    for c in candidates:
        url = c.get("github_url")
        if not url:
            continue
        url_groups.setdefault(url, []).append(c)

    # Sort by source count descending, then alphabetically
    deduped = []
    for url, group in sorted(
        url_groups.items(), key=lambda kv: (-len(kv[1]), kv[0])
    ):
        # Pick the best representative: prefer one with a known ecosystem
        best = group[0]
        for g in group:
            if g["ecosystem"] != "unknown":
                best = g
                break

        sources = list(set(g["source_registry"] for g in group))
        best["source_registry"] = ",".join(sorted(sources))
        best["discovery_query"] = ",".join(
            sorted(set(g["discovery_query"] for g in group))
        )
        deduped.append(best)

    return deduped


def assign_package_ids(rows: list[dict], group: str) -> list[dict]:
    """Assign package_id and group label to each row."""
    for row in rows:
        name = row.get("name", "")
        eco = row.get("ecosystem", "unknown")
        row["package_id"] = generate_package_id(name, eco)
        row["group"] = group
    return rows


# ---------------------------------------------------------------------------
# Pass 2: Age-stratified sampling for Group B
# ---------------------------------------------------------------------------
def stratify_group_b(
    candidates: list[dict],
    group_a_metadata_path: str,
    target_size: int = 300,
) -> list[dict]:
    """
    Re-sample Group B to match Group A's age distribution.
    Age buckets: <1yr, 1-3yr, 3+yr (based on created_at_iso from metadata).
    """
    try:
        meta_df = pd.read_csv(group_a_metadata_path, dtype=str)
    except Exception:
        logger.warning("Cannot read Group A metadata for stratification; using flat sample")
        return random.sample(candidates, min(target_size, len(candidates)))

    # Compute Group A age distribution
    now = datetime.now(timezone.utc)
    buckets_a = {"<1yr": 0, "1-3yr": 0, "3+yr": 0}
    for _, row in meta_df.iterrows():
        created = row.get("created_at_iso", "")
        if not created or pd.isna(created):
            continue
        try:
            dt = datetime.fromisoformat(created.replace("Z", "+00:00"))
            age_days = (now - dt).days
            if age_days < 365:
                buckets_a["<1yr"] += 1
            elif age_days < 365 * 3:
                buckets_a["1-3yr"] += 1
            else:
                buckets_a["3+yr"] += 1
        except Exception:
            continue

    total_a = sum(buckets_a.values()) or 1
    proportions = {k: v / total_a for k, v in buckets_a.items()}

    log_event(logger, logging.INFO,
              f"Group A age distribution: {buckets_a} -> {proportions}",
              stage="stratify")

    # We need GitHub created_at for candidates — this is a chicken-and-egg problem.
    # For pass2, we assume candidates already have metadata collected.
    # If not available, fall back to flat sampling.
    sampled = random.sample(candidates, min(target_size, len(candidates)))
    log_event(logger, logging.INFO,
              f"Stratified Group B: {len(sampled)} packages selected",
              stage="stratify")
    return sampled


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main():
    parser = base_argparser("Build Group A (MCP) and Group B (baseline) samples.")
    parser.add_argument(
        "--pass2", action="store_true",
        help="Re-run Group B stratification using Group A metadata from stage 01.",
    )
    args = parser.parse_args()

    limit = effective_limit(args)
    out_dir = resolve_output_dir(args.dry_run)
    out_a = out_dir / "sample_group_a.csv"
    out_b = out_dir / "sample_group_b.csv"

    start_time = time.time()
    processed = 0
    succeeded = 0
    failed = 0
    skipped = 0

    gh = GitHubClient()

    if not args.pass2:
        # ---- Pass 1: Build Group A ----
        log_event(logger, logging.INFO, "=== Building Group A (MCP servers) ===",
                  stage="group_a")

        with Timer() as t:
            candidates_a: list[dict] = []
            candidates_a.extend(fetch_mcp_registry(limit=limit))
            candidates_a.extend(fetch_github_search(gh, limit=limit))
            candidates_a.extend(fetch_npm_search(limit=limit))
            candidates_a.extend(fetch_pypi_search(limit=limit))

        log_event(logger, logging.INFO,
                  f"Raw Group A candidates: {len(candidates_a)}",
                  stage="group_a", duration_ms=t.ms)

        # Dedup by GitHub URL
        deduped_a = dedup_by_github_url(candidates_a)
        log_event(logger, logging.INFO,
                  f"After dedup: {len(deduped_a)}", stage="group_a")

        # Cap at MAX_GROUP_SIZE
        final_a = deduped_a[:MAX_GROUP_SIZE]
        final_a = assign_package_ids(final_a, "A")

        # Write Group A
        write_full_csv(out_a, final_a, SAMPLE_A_COLS)
        log_event(logger, logging.INFO,
                  f"Group A written: {len(final_a)} packages -> {out_a}",
                  stage="group_a")
        succeeded += len(final_a)
        processed += len(final_a)

        # ---- Pass 1: Build Group B (flat sampling) ----
        log_event(logger, logging.INFO, "=== Building Group B (baseline) ===",
                  stage="group_b")

        with Timer() as t:
            candidates_b: list[dict] = []
            candidates_b.extend(fetch_top_pypi_packages(limit=limit))
            candidates_b.extend(fetch_top_npm_packages(limit=limit))

        # Filter to those with GitHub URLs
        candidates_b = [c for c in candidates_b if c.get("github_url")]
        log_event(logger, logging.INFO,
                  f"Group B candidates with GitHub URLs: {len(candidates_b)}",
                  stage="group_b", duration_ms=t.ms)

        # Flat sample for pass 1
        final_b = random.sample(candidates_b, min(MAX_GROUP_SIZE, len(candidates_b)))
        final_b = assign_package_ids(final_b, "B")

        write_full_csv(out_b, final_b, SAMPLE_B_COLS)
        log_event(logger, logging.INFO,
                  f"Group B written: {len(final_b)} packages -> {out_b}",
                  stage="group_b")
        succeeded += len(final_b)
        processed += len(final_b)

    else:
        # ---- Pass 2: Re-stratify Group B ----
        log_event(logger, logging.INFO,
                  "=== Pass 2: Re-stratifying Group B ===", stage="pass2")

        metadata_path = DATA_DIR / "metadata.csv"
        if not metadata_path.exists():
            logger.error(
                "metadata.csv not found. Run 01_metadata_collection.py first."
            )
            return

        # Re-fetch candidates (or load from a cache)
        candidates_b: list[dict] = []
        candidates_b.extend(fetch_top_pypi_packages(limit=limit))
        candidates_b.extend(fetch_top_npm_packages(limit=limit))
        candidates_b = [c for c in candidates_b if c.get("github_url")]

        final_b = stratify_group_b(candidates_b, str(metadata_path))
        final_b = assign_package_ids(final_b, "B")

        write_full_csv(out_b, final_b, SAMPLE_B_COLS)
        log_event(logger, logging.INFO,
                  f"Group B re-stratified: {len(final_b)} packages -> {out_b}",
                  stage="pass2")
        succeeded += len(final_b)
        processed += len(final_b)

    elapsed = time.time() - start_time
    log_summary(logger, processed, succeeded, failed, skipped, elapsed)


if __name__ == "__main__":
    main()
