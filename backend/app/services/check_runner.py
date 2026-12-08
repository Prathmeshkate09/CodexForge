from __future__ import annotations

import ast
import base64
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

import httpx
import yaml  # type: ignore[import-untyped]

from app.core.config import Settings
from app.core.github_client import (
    SECRET_CONTENT_PATTERNS,
    GitHubClient,
    is_path_redacted,
    redact_untrusted_text,
)
from app.services.snapshot_builder import build_sanitized_workspace_tarball

_MISSING_MODULE_PATTERN = re.compile(r"ModuleNotFoundError:\s+No module named '([^']+)'")


@dataclass(frozen=True)
class RepoSnapshotContext:
    """Pinned repository snapshot target used by isolated sandbox checks."""

    github_client: GitHubClient
    installation_id: int
    owner: str
    repo: str
    commit_sha: str


class CheckRunner(Protocol):
    """Abstraction for controlled patch verification (static locally, sandboxed at scale)."""

    async def run_checks(
        self,
        *,
        changed_files: dict[str, str],
        base_files: dict[str, str],
        repo_snapshot: RepoSnapshotContext | None = None,
    ) -> list[dict[str, str]]: ...


def _run_policy_and_syntax_checks(
    *,
    changed_files: dict[str, str],
    base_files: dict[str, str],
    now: str,
) -> tuple[list[dict[str, str]], bool]:
    results: list[dict[str, str]] = []

    policy_failures: list[str] = []
    for path, content in changed_files.items():
        normalized = path.replace("\\", "/")
        if ".." in normalized.split("/") or normalized.startswith("/"):
            policy_failures.append(f"Unsafe path traversal: {path}")
        elif is_path_redacted(path):
            policy_failures.append(f"Redacted/sensitive path blocked: {path}")
        elif path not in base_files:
            policy_failures.append(f"Edit outside fetched approved plan files: {path}")
        for pattern, _ in SECRET_CONTENT_PATTERNS:
            if pattern.search(content):
                policy_failures.append(f"Potential secret detected inside {path}")

    results.append(
        {
            "command_label": "CodexForge path & secret policy",
            "outcome": "failed" if policy_failures else "passed",
            "summary": (
                "; ".join(policy_failures)
                if policy_failures
                else (
                    f"Verified {len(changed_files)} file(s) match approved scope "
                    "with no secrets."
                )
            ),
            "completed_at": now,
        }
    )

    syntax_errors: list[str] = []
    validated_count = 0
    for path, content in changed_files.items():
        lower = path.lower()
        if lower.endswith(".py"):
            validated_count += 1
            try:
                ast.parse(content, filename=path)
            except SyntaxError as exc:
                syntax_errors.append(f"{path}:{exc.lineno}: {exc.msg}")
        elif lower.endswith(".json"):
            validated_count += 1
            try:
                json.loads(content)
            except json.JSONDecodeError as exc:
                syntax_errors.append(f"{path}:{exc.lineno}: {exc.msg}")
        elif lower.endswith((".yml", ".yaml")):
            validated_count += 1
            try:
                yaml.safe_load(content)
            except yaml.YAMLError as exc:
                syntax_errors.append(f"{path}: {exc}")

    if validated_count > 0:
        results.append(
            {
                "command_label": "In-memory syntax validation (Python / JSON / YAML)",
                "outcome": "failed" if syntax_errors else "passed",
                "summary": (
                    "; ".join(syntax_errors)
                    if syntax_errors
                    else f"Parsed {validated_count} modified file(s) with zero syntax errors."
                ),
                "completed_at": now,
            }
        )

    has_failures = bool(policy_failures or syntax_errors)
    return results, has_failures


class StaticCheckRunner:
    """In-memory syntax, path-policy, and secret-redaction checks (never runs untrusted code)."""

    async def run_checks(
        self,
        *,
        changed_files: dict[str, str],
        base_files: dict[str, str],
        repo_snapshot: RepoSnapshotContext | None = None,
    ) -> list[dict[str, str]]:
        del repo_snapshot
        now = datetime.now(UTC).isoformat()

        if not changed_files:
            return [
                {
                    "command_label": "CodexForge patch scope check",
                    "outcome": "not_run",
                    "summary": (
                        "No modified source files were generated for this run; "
                        "only an audit manifest will be created if Gate 2 is approved."
                    ),
                    "completed_at": now,
                }
            ]

        results, _ = _run_policy_and_syntax_checks(
            changed_files=changed_files,
            base_files=base_files,
            now=now,
        )
        results.append(
            {
                "command_label": "Repository test suite (isolated sandbox)",
                "outcome": "not_run",
                "summary": (
                    "Full repository tests are not executed in the API container for security; "
                    "GitHub Actions on the Draft PR will run the full CI suite after "
                    "Gate 2 approval."
                ),
                "completed_at": now,
            }
        )
        return results


def _has_python_project_markers(file_paths: list[str]) -> bool:
    if any(
        p in {"pyproject.toml", "pytest.ini", "setup.cfg", "requirements.txt"} for p in file_paths
    ):
        return True
    has_py = any(p.endswith(".py") for p in file_paths)
    has_tests = any(
        p.startswith("tests/") or "/test_" in f"/{p}" or p.endswith("_test.py") for p in file_paths
    )
    return has_py and has_tests


def _local_python_roots(file_paths: list[str]) -> set[str]:
    roots: set[str] = set()
    for path in file_paths:
        parts = path.split("/")
        if parts:
            roots.add(parts[0].removesuffix(".py"))
        if len(parts) >= 2 and parts[0] == "src":
            roots.add(parts[1].removesuffix(".py"))
    return roots


class DockerSandboxCheckRunner:
    """Runs allowlisted lint and test profiles inside air-gapped ephemeral Docker containers."""

    def __init__(
        self,
        *,
        sandbox_runner_url: str,
        shared_secret: str | None = None,
        timeout_seconds: int = 60,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._runner_url = sandbox_runner_url.rstrip("/")
        self._shared_secret = shared_secret
        self._timeout_seconds = timeout_seconds
        self._client = http_client
        self._archive_cache: dict[tuple[int, str, str, str], bytes] = {}

    async def _invoke_profile(
        self,
        *,
        profile: Literal["python-ruff", "python-pytest"],
        archive_b64: str,
    ) -> tuple[int, str, bool]:
        headers = {"Content-Type": "application/json"}
        if self._shared_secret:
            headers["X-Sandbox-Token"] = self._shared_secret

        owns_client = self._client is None
        client = self._client or httpx.AsyncClient(
            timeout=float(self._timeout_seconds + 15),
            trust_env=False,
        )
        try:
            resp = await client.post(
                f"{self._runner_url}/v1/run-checks",
                headers=headers,
                json={
                    "profile": profile,
                    "timeout_seconds": self._timeout_seconds,
                    "workspace_tar_b64": archive_b64,
                },
            )
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
            exit_code = int(data.get("exit_code", 1))
            timed_out = bool(data.get("timed_out", False))
            raw_output = str(data.get("output") or "").strip()
            clean_output = redact_untrusted_text(raw_output)[:3500]
            return exit_code, clean_output, timed_out
        finally:
            if owns_client:
                await client.aclose()

    async def run_checks(
        self,
        *,
        changed_files: dict[str, str],
        base_files: dict[str, str],
        repo_snapshot: RepoSnapshotContext | None = None,
    ) -> list[dict[str, str]]:
        now = datetime.now(UTC).isoformat()

        if not changed_files:
            return [
                {
                    "command_label": "CodexForge patch scope check",
                    "outcome": "not_run",
                    "summary": (
                        "No modified source files were generated for this run; "
                        "only an audit manifest will be created if Gate 2 is approved."
                    ),
                    "completed_at": now,
                }
            ]

        results, has_static_failures = _run_policy_and_syntax_checks(
            changed_files=changed_files,
            base_files=base_files,
            now=now,
        )
        if has_static_failures:
            return results

        raw_archive: bytes | None = None
        if repo_snapshot is not None:
            cache_key = (
                repo_snapshot.installation_id,
                repo_snapshot.owner,
                repo_snapshot.repo,
                repo_snapshot.commit_sha,
            )
            raw_archive = self._archive_cache.get(cache_key)
            if raw_archive is None:
                try:
                    raw_archive = await repo_snapshot.github_client.get_repository_archive(
                        installation_id=repo_snapshot.installation_id,
                        owner=repo_snapshot.owner,
                        repo=repo_snapshot.repo,
                        commit_sha=repo_snapshot.commit_sha,
                    )
                    if len(self._archive_cache) >= 2:
                        self._archive_cache.clear()
                    self._archive_cache[cache_key] = raw_archive
                except Exception as exc:
                    reason = str(exc).strip() or type(exc).__name__
                    results.append(
                        {
                            "command_label": "Repository test suite (isolated sandbox)",
                            "outcome": "failed",
                            "summary": (
                                f"Failed to fetch pinned snapshot archive for sandbox: {reason}"
                            ),
                            "completed_at": now,
                        }
                    )
                    return results

        archive_bytes, clean_paths = build_sanitized_workspace_tarball(
            raw_archive,
            changed_files=changed_files,
            base_files=base_files,
        )
        if not _has_python_project_markers(clean_paths):
            results.append(
                {
                    "command_label": "Repository test suite (isolated sandbox)",
                    "outcome": "not_run",
                    "summary": (
                        "No supported offline Python check profile matched this repository; "
                        "GitHub Actions on the Draft PR will run the full CI suite."
                    ),
                    "completed_at": now,
                }
            )
            return results

        archive_b64 = base64.b64encode(archive_bytes).decode("ascii")
        local_roots = _local_python_roots(clean_paths)

        # 1. Ruff lint profile
        try:
            ruff_rc, ruff_out, ruff_timeout = await self._invoke_profile(
                profile="python-ruff",
                archive_b64=archive_b64,
            )
            if ruff_timeout:
                results.append(
                    {
                        "command_label": "Sandbox Ruff lint",
                        "outcome": "failed",
                        "summary": f"Ruff lint timed out after {self._timeout_seconds}s.",
                        "completed_at": datetime.now(UTC).isoformat(),
                    }
                )
            elif ruff_rc == 0:
                results.append(
                    {
                        "command_label": "Sandbox Ruff lint",
                        "outcome": "passed",
                        "summary": ruff_out or "ruff check passed with zero lint violations.",
                        "completed_at": datetime.now(UTC).isoformat(),
                    }
                )
            else:
                results.append(
                    {
                        "command_label": "Sandbox Ruff lint",
                        "outcome": "failed",
                        "summary": ruff_out or f"ruff check exited with code {ruff_rc}.",
                        "completed_at": datetime.now(UTC).isoformat(),
                    }
                )
        except Exception as exc:
            results.append(
                {
                    "command_label": "Sandbox Ruff lint",
                    "outcome": "failed",
                    "summary": f"Sandbox runner error during Ruff lint: {exc}",
                    "completed_at": datetime.now(UTC).isoformat(),
                }
            )

        # 2. Pytest profile
        try:
            pytest_rc, pytest_out, pytest_timeout = await self._invoke_profile(
                profile="python-pytest",
                archive_b64=archive_b64,
            )
            missing_match = _MISSING_MODULE_PATTERN.search(pytest_out)
            missing_root = missing_match.group(1).split(".")[0] if missing_match else None
            if pytest_timeout:
                results.append(
                    {
                        "command_label": "Sandbox Pytest suite",
                        "outcome": "failed",
                        "summary": f"Pytest timed out after {self._timeout_seconds}s.",
                        "completed_at": datetime.now(UTC).isoformat(),
                    }
                )
            elif pytest_rc == 0:
                results.append(
                    {
                        "command_label": "Sandbox Pytest suite",
                        "outcome": "passed",
                        "summary": pytest_out or "pytest passed all collected tests.",
                        "completed_at": datetime.now(UTC).isoformat(),
                    }
                )
            elif pytest_rc == 5:
                results.append(
                    {
                        "command_label": "Sandbox Pytest suite",
                        "outcome": "not_run",
                        "summary": "No pytest tests collected in repository.",
                        "completed_at": datetime.now(UTC).isoformat(),
                    }
                )
            elif (
                pytest_rc in {1, 2, 3, 4}
                and missing_root is not None
                and missing_root not in local_roots
            ):
                missing_pkg = missing_match.group(1) if missing_match else missing_root
                results.append(
                    {
                        "command_label": "Sandbox Pytest suite",
                        "outcome": "not_run",
                        "summary": (
                            f"Third-party dependency '{missing_pkg}' is not bundled in the "
                            "offline sandbox; GitHub Actions on the Draft PR verifies the full "
                            "dependency environment."
                        ),
                        "completed_at": datetime.now(UTC).isoformat(),
                    }
                )
            else:
                results.append(
                    {
                        "command_label": "Sandbox Pytest suite",
                        "outcome": "failed",
                        "summary": pytest_out or f"pytest exited with code {pytest_rc}.",
                        "completed_at": datetime.now(UTC).isoformat(),
                    }
                )
        except Exception as exc:
            results.append(
                {
                    "command_label": "Sandbox Pytest suite",
                    "outcome": "failed",
                    "summary": f"Sandbox runner error during Pytest execution: {exc}",
                    "completed_at": datetime.now(UTC).isoformat(),
                }
            )

        return results


def build_check_runner(settings: Settings) -> CheckRunner:
    """Instantiate configured CheckRunner implementation."""

    if settings.check_runner_mode == "sandbox" and settings.sandbox_runner_url is not None:
        return DockerSandboxCheckRunner(
            sandbox_runner_url=settings.sandbox_runner_url,
            shared_secret=(
                settings.sandbox_runner_shared_secret.get_secret_value()
                if settings.sandbox_runner_shared_secret is not None
                else None
            ),
            timeout_seconds=settings.sandbox_timeout_seconds,
        )
    return StaticCheckRunner()
