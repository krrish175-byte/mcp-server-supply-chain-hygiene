"""
Subprocess wrapper for external CLI tools (syft, scorecard, slsa-verifier).

Captures stdout + stderr, returns structured result.
Wrapped in retry for transient failures.
"""

import subprocess
from dataclasses import dataclass

from utils.retry import retry_with_backoff


@dataclass
class CLIResult:
    returncode: int
    stdout: str
    stderr: str

    @property
    def success(self) -> bool:
        return self.returncode == 0


def run_cli(
    cmd: list[str],
    timeout: int = 300,
    env: dict[str, str] | None = None,
    cwd: str | None = None,
) -> CLIResult:
    """
    Run an external CLI command, capture output.
    Does NOT retry — callers should wrap in retry_with_backoff if desired.
    """
    import os as _os

    run_env = _os.environ.copy()
    if env:
        run_env.update(env)

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=run_env,
            cwd=cwd,
        )
        return CLIResult(
            returncode=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
        )
    except subprocess.TimeoutExpired:
        return CLIResult(returncode=-1, stdout="", stderr=f"Timeout after {timeout}s")
    except FileNotFoundError as e:
        return CLIResult(returncode=-1, stdout="", stderr=f"Command not found: {e}")


@retry_with_backoff(max_retries=2, base_delay=2.0)
def run_cli_with_retry(
    cmd: list[str],
    timeout: int = 300,
    env: dict[str, str] | None = None,
    cwd: str | None = None,
) -> CLIResult:
    """Run CLI with retry. Raises on non-zero exit for retry to catch."""
    result = run_cli(cmd, timeout=timeout, env=env, cwd=cwd)
    if not result.success:
        raise RuntimeError(
            f"CLI failed (rc={result.returncode}): {result.stderr[:500]}"
        )
    return result
