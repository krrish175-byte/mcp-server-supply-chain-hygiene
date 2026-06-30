"""
GitHub REST API client with proactive rate-limit awareness.

Reads X-RateLimit-Remaining from every response header.
If remaining quota < 50, sleeps until X-RateLimit-Reset.
All methods use retry_with_backoff.
"""

import logging
import os
import time
from datetime import datetime, timezone

import requests

from utils.retry import retry_with_backoff, RetryExhaustedError

_GITHUB_API = "https://api.github.com"


class GitHubRateLimitError(Exception):
    """Raised when we need to wait for rate limit reset."""
    pass


class GitHubClient:
    """Thread-unsafe GitHub REST API client with rate-limit awareness."""

    def __init__(self, token: str | None = None):
        self.token = token or os.environ.get("GITHUB_TOKEN", "")
        self.session = requests.Session()
        if self.token:
            self.session.headers["Authorization"] = f"Bearer {self.token}"
        self.session.headers["Accept"] = "application/vnd.github+json"
        self.session.headers["X-GitHub-Api-Version"] = "2022-11-28"
        self.logger = logging.getLogger("github_client")

    def _check_rate_limit(self, resp: requests.Response) -> None:
        """Sleep proactively if remaining quota drops below 50."""
        remaining = resp.headers.get("X-RateLimit-Remaining")
        reset_at = resp.headers.get("X-RateLimit-Reset")
        if remaining is not None and int(remaining) < 50 and reset_at is not None:
            reset_ts = int(reset_at)
            now_ts = int(time.time())
            sleep_secs = max(reset_ts - now_ts + 1, 0)
            if sleep_secs > 0:
                self.logger.warning(
                    f"GitHub rate limit low ({remaining} remaining). "
                    f"Sleeping {sleep_secs}s until reset."
                )
                time.sleep(sleep_secs)

    def _request(self, method: str, url: str, **kwargs) -> requests.Response:
        """Make an HTTP request with rate-limit checking."""
        resp = self.session.request(method, url, **kwargs)
        self._check_rate_limit(resp)
        if resp.status_code == 403 and "rate limit" in resp.text.lower():
            raise GitHubRateLimitError(resp.text)
        resp.raise_for_status()
        return resp

    @retry_with_backoff(max_retries=4, base_delay=2.0)
    def get(self, path: str, params: dict | None = None) -> requests.Response:
        """GET request to GitHub API."""
        url = f"{_GITHUB_API}{path}" if path.startswith("/") else path
        return self._request("GET", url, params=params, timeout=30)

    def get_repo(self, owner: str, repo: str) -> dict:
        """Fetch repository metadata."""
        resp = self.get(f"/repos/{owner}/{repo}")
        return resp.json()

    def get_contributor_count(self, owner: str, repo: str) -> int:
        """
        Estimate contributor count via Link header pagination trick.
        GET /repos/{owner}/{repo}/contributors?per_page=1&anon=true
        Parse the 'last' page number from the Link header.
        """
        resp = self.get(
            f"/repos/{owner}/{repo}/contributors",
            params={"per_page": "1", "anon": "true"},
        )
        link = resp.headers.get("Link", "")
        if "last" in link:
            # Parse: <...?page=42>; rel="last"
            import re
            m = re.search(r'[&?]page=(\d+)>;\s*rel="last"', link)
            if m:
                return int(m.group(1))
        # No Link header → response itself is the full list
        data = resp.json()
        if isinstance(data, list):
            return len(data)
        return 0

    def search_repos(
        self, query: str, per_page: int = 100, max_pages: int = 10
    ) -> list[dict]:
        """
        Search repositories with pagination.
        GitHub limits search to first 1000 results.
        """
        items: list[dict] = []
        for page in range(1, max_pages + 1):
            resp = self.get(
                "/search/repositories",
                params={"q": query, "per_page": str(per_page), "page": str(page)},
            )
            data = resp.json()
            batch = data.get("items", [])
            items.extend(batch)
            if len(batch) < per_page:
                break
            if len(items) >= data.get("total_count", 0):
                break
        return items

    def get_latest_release(self, owner: str, repo: str) -> dict | None:
        """Fetch latest release. Returns None if no releases."""
        try:
            resp = self.get(f"/repos/{owner}/{repo}/releases/latest")
            return resp.json()
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                return None
            raise

    def download_asset(self, url: str, dest_path: str) -> None:
        """Download a release asset to a local file."""
        resp = self.session.get(
            url,
            headers={"Accept": "application/octet-stream"},
            timeout=120,
            stream=True,
        )
        resp.raise_for_status()
        with open(dest_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=8192):
                f.write(chunk)
