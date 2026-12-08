from __future__ import annotations

import base64
import fnmatch
import re
import time
from typing import Any, cast
from urllib.parse import urlsplit

import httpx
import jwt

from app.core.config import Settings
from app.core.errors import (
    AuthorizationError,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
)

SECRET_CONTENT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (
        re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{20,}\b"),
        "[REDACTED_GITHUB_TOKEN]",
    ),
    (
        re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
        "[REDACTED_GITHUB_TOKEN]",
    ),
    (
        re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b"),
        "[REDACTED_API_KEY]",
    ),
    (
        re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
        "[REDACTED_GOOGLE_API_KEY]",
    ),
    (
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
        "[REDACTED_AWS_KEY]",
    ),
    (
        re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[A-Za-z0-9._~+/-]+=*"),
        r"\1[REDACTED_TOKEN]",
    ),
)


def redact_untrusted_text(content: str) -> str:
    """Scrubs known secret/token patterns from untrusted repository files and CI logs."""
    sanitized = content
    for pattern, replacement in SECRET_CONTENT_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    return sanitized


REDACTED_PATTERNS: tuple[str, ...] = (
    ".env*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.cert",
    "id_rsa*",
    "id_ed25519*",
    "id_ecdsa*",
    "service-account*.json",
    "*credential*",
    "*secret*",
    "*.png",
    "*.jpg",
    "*.jpeg",
    "*.gif",
    "*.ico",
    "*.pdf",
    "*.zip",
    "*.tar",
    "*.gz",
    "*.tgz",
    "*.7z",
    "*.exe",
    "*.dll",
    "*.so",
    "*.dylib",
    "*.bin",
    "*.wasm",
    "*.pyc",
    "*.pyo",
    "*.class",
    "*.jar",
    "*.sqlite",
    "*.db",
)

REDACTED_DIRECTORY_PARTS: tuple[str, ...] = (
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    "dist",
    "build",
    "target",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
)


def is_path_redacted(path: str) -> bool:
    """Returns True if path contains sensitive secrets, binary files, or dependency cache."""
    normalized = path.replace("\\", "/").strip("/").lower()
    parts = normalized.split("/")

    for part in parts:
        if part in REDACTED_DIRECTORY_PARTS:
            return True

    filename = parts[-1]
    for pattern in REDACTED_PATTERNS:
        if fnmatch.fnmatch(filename, pattern):
            return True

    return False


class GitHubClient:
    """Read-only GitHub App client for repository evidence collection and commit pinning."""

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._client = http_client
        self._token_cache: dict[int, tuple[str, float]] = {}

    def _get_app_jwt(self) -> str:
        if self._settings.github_app_id is None:
            raise AuthorizationError("GitHub App ID is not configured.")
        private_key = self._settings.get_github_private_key_pem()
        if not private_key:
            raise AuthorizationError("GitHub App private key is not configured.")

        now = int(time.time())
        payload = {
            "iat": now - 60,
            "exp": now + 600,
            "iss": str(self._settings.github_app_id),
        }
        return jwt.encode(payload, private_key, algorithm="RS256")

    async def get_installation_access_token(self, installation_id: int) -> str:
        now = time.time()
        cached = self._token_cache.get(installation_id)
        if cached is not None:
            token, expires_at = cached
            if expires_at - now > 120:
                return token

        app_jwt = self._get_app_jwt()
        headers = {
            "Authorization": f"Bearer {app_jwt}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        url = f"https://api.github.com/app/installations/{installation_id}/access_tokens"

        client = self._client or httpx.AsyncClient(timeout=15.0)
        try:
            resp = await client.post(url, headers=headers)
            if resp.status_code == 404:
                raise NotFoundError("GitHub App installation was not found or access was revoked.")
            if resp.status_code not in (200, 201):
                raise ServiceUnavailableError(
                    f"GitHub App token exchange failed with status {resp.status_code}."
                )
            data = resp.json()
            minted_token: str = data["token"]
            expires_at_epoch = now + 3500.0
            self._token_cache[installation_id] = (minted_token, expires_at_epoch)
            return minted_token
        finally:
            if self._client is None:
                await client.aclose()

    async def _authed_request(
        self,
        method: str,
        path: str,
        installation_id: int,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> httpx.Response:
        token = await self.get_installation_access_token(installation_id)
        headers = {
            "Authorization": f"token {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        url = f"https://api.github.com{path}"

        client = self._client or httpx.AsyncClient(timeout=20.0)
        try:
            resp = await client.request(method, url, headers=headers, params=params, json=json_body)
            return resp
        finally:
            if self._client is None:
                await client.aclose()

    async def get_branch_commit(
        self,
        installation_id: int,
        owner: str,
        repo: str,
        branch: str,
    ) -> tuple[str, str]:
        """Returns (branch, commit_sha) for an explicit branch name."""
        commit_resp = await self._authed_request(
            "GET", f"/repos/{owner}/{repo}/commits/{branch}", installation_id
        )
        if commit_resp.status_code == 404:
            raise NotFoundError(f"Branch '{branch}' not found in {owner}/{repo}.")
        if commit_resp.status_code != 200:
            raise ServiceUnavailableError(f"Failed to fetch HEAD commit for branch {branch}.")
        commit_data = commit_resp.json()
        commit_sha: str = commit_data["sha"]
        return branch, commit_sha

    async def get_default_branch_commit(
        self,
        installation_id: int,
        owner: str,
        repo: str,
    ) -> tuple[str, str]:
        """Returns (default_branch, commit_sha)."""
        resp = await self._authed_request("GET", f"/repos/{owner}/{repo}", installation_id)
        if resp.status_code == 404:
            raise NotFoundError(f"Repository {owner}/{repo} not found on GitHub.")
        if resp.status_code != 200:
            raise ServiceUnavailableError("Failed to fetch repository information from GitHub.")

        repo_data = resp.json()
        default_branch: str = repo_data.get("default_branch", "main")
        return await self.get_branch_commit(installation_id, owner, repo, default_branch)

    async def get_pull_request(
        self,
        installation_id: int,
        owner: str,
        repo: str,
        pr_number: int,
    ) -> dict[str, Any]:
        """Fetch normalized pull request metadata for ownership and head SHA verification."""
        resp = await self._authed_request(
            "GET", f"/repos/{owner}/{repo}/pulls/{pr_number}", installation_id
        )
        if resp.status_code == 404:
            raise NotFoundError(f"Pull request #{pr_number} was not found on {owner}/{repo}.")
        if resp.status_code != 200:
            raise ServiceUnavailableError(f"Failed to fetch pull request #{pr_number} from GitHub.")
        data = resp.json()
        raw_head = data.get("head")
        head: dict[str, Any] = raw_head if isinstance(raw_head, dict) else {}
        raw_base = data.get("base")
        base: dict[str, Any] = raw_base if isinstance(raw_base, dict) else {}
        raw_head_repo = head.get("repo")
        head_repo: dict[str, Any] = raw_head_repo if isinstance(raw_head_repo, dict) else {}
        return {
            "number": int(data["number"]),
            "url": str(data["html_url"]),
            "state": str(data.get("state", "unknown")),
            "draft": bool(data.get("draft", False)),
            "head_branch": str(head.get("ref", "")),
            "head_sha": str(head.get("sha", "")),
            "base_branch": str(base.get("ref", "")),
            "head_repo_full_name": str(head_repo.get("full_name", "")),
        }

    async def get_latest_workflow_run_for_commit(
        self,
        installation_id: int,
        owner: str,
        repo: str,
        *,
        head_sha: str,
    ) -> dict[str, Any]:
        """Inspect GitHub Actions runs for head_sha and return summarized CI status."""
        resp = await self._authed_request(
            "GET",
            f"/repos/{owner}/{repo}/actions/runs",
            installation_id,
            params={"head_sha": head_sha, "per_page": 10},
        )
        if resp.status_code != 200:
            return {
                "ci_status": "unknown",
                "failed_ci_url": None,
                "failed_job_name": None,
                "actions_run_id": None,
            }
        runs = resp.json().get("workflow_runs", [])
        if not isinstance(runs, list) or not runs:
            return {
                "ci_status": "unknown",
                "failed_ci_url": None,
                "failed_job_name": None,
                "actions_run_id": None,
            }
        for wf in runs:
            if not isinstance(wf, dict):
                continue
            if wf.get("status") != "completed":
                return {
                    "ci_status": "pending",
                    "failed_ci_url": None,
                    "failed_job_name": None,
                    "actions_run_id": wf.get("id"),
                }
        for wf in runs:
            if not isinstance(wf, dict):
                continue
            if wf.get("conclusion") in {"failure", "timed_out", "cancelled", "action_required"}:
                return {
                    "ci_status": "failure",
                    "failed_ci_url": str(wf.get("html_url", "")) or None,
                    "failed_job_name": str(wf.get("name", "")) or None,
                    "actions_run_id": wf.get("id"),
                }
        return {
            "ci_status": "success",
            "failed_ci_url": None,
            "failed_job_name": None,
            "actions_run_id": None,
        }

    async def get_repository_tree(
        self,
        installation_id: int,
        owner: str,
        repo: str,
        commit_sha: str,
    ) -> list[dict[str, Any]]:
        """Returns safe, un-redacted repository tree entries."""
        resp = await self._authed_request(
            "GET",
            f"/repos/{owner}/{repo}/git/trees/{commit_sha}",
            installation_id,
            params={"recursive": "1"},
        )
        if resp.status_code != 200:
            raise ServiceUnavailableError("Failed to fetch repository git tree from GitHub.")

        tree = resp.json().get("tree", [])
        safe_tree: list[dict[str, Any]] = []
        for item in tree:
            item_path = item.get("path", "")
            if not is_path_redacted(item_path):
                safe_tree.append(item)
        return safe_tree

    async def get_repository_installation(self, owner: str, repo: str) -> int:
        """Verifies server-side that the configured GitHub App is installed on owner/repo."""
        app_jwt = self._get_app_jwt()
        headers = {
            "Authorization": f"Bearer {app_jwt}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        url = f"https://api.github.com/repos/{owner}/{repo}/installation"
        client = self._client or httpx.AsyncClient(timeout=15.0)
        try:
            resp = await client.get(url, headers=headers)
            if resp.status_code == 404:
                raise NotFoundError(
                    f"The CodexForge GitHub App is not installed on {owner}/{repo} yet. "
                    "Install it on GitHub first, then retry verification."
                )
            if resp.status_code != 200:
                raise ServiceUnavailableError(
                    f"GitHub installation verification failed with status {resp.status_code}."
                )
            data = resp.json()
            installation_id = data.get("id")
            if not isinstance(installation_id, int):
                raise ServiceUnavailableError("GitHub returned an invalid installation identifier.")
            return installation_id
        finally:
            if self._client is None:
                await client.aclose()

    async def get_failed_workflow_logs(
        self,
        installation_id: int,
        owner: str,
        repo: str,
        actions_run_id: int,
        max_lines: int = 100,
    ) -> str:
        """Fetches bounded, redacted failing CI job summary and log tail for failed_ci items."""
        jobs_resp = await self._authed_request(
            "GET",
            f"/repos/{owner}/{repo}/actions/runs/{actions_run_id}/jobs",
            installation_id,
        )
        if jobs_resp.status_code != 200:
            return ""
        jobs = jobs_resp.json().get("jobs", [])
        failed_jobs = [j for j in jobs if isinstance(j, dict) and j.get("conclusion") == "failure"]
        if not failed_jobs:
            return ""

        target_job = failed_jobs[0]
        failed_steps = [
            str(step.get("name"))
            for step in target_job.get("steps", [])
            if isinstance(step, dict) and step.get("conclusion") == "failure"
        ]
        summary_lines = [
            f"Failing job: {target_job.get('name', 'unknown')}",
            f"Failing steps: {', '.join(failed_steps) if failed_steps else 'unknown'}",
        ]
        job_id = target_job.get("id")
        if isinstance(job_id, int):
            log_resp = await self._authed_request(
                "GET",
                f"/repos/{owner}/{repo}/actions/jobs/{job_id}/logs",
                installation_id,
            )
            raw_log_text = ""
            if log_resp.status_code == 200:
                raw_log_text = log_resp.text
            elif log_resp.status_code == 302:
                redirect_url = log_resp.headers.get("location")
                if redirect_url and redirect_url.startswith("https://"):
                    blob_client = self._client or httpx.AsyncClient(
                        timeout=15.0, follow_redirects=True
                    )
                    try:
                        blob_resp = await blob_client.get(redirect_url)
                        if blob_resp.status_code == 200:
                            raw_log_text = blob_resp.text
                    finally:
                        if self._client is None:
                            await blob_client.aclose()
            if raw_log_text:
                tail = raw_log_text.splitlines()[-max_lines:]
                summary_lines.append("Log tail:")
                summary_lines.extend(tail)

        return redact_untrusted_text("\n".join(summary_lines))

    async def get_file_content(
        self,
        installation_id: int,
        owner: str,
        repo: str,
        path: str,
        commit_sha: str,
        max_lines: int = 400,
        redact: bool = True,
    ) -> str:
        """Fetches decoded, redacted, bounded file content."""
        if is_path_redacted(path):
            raise ConflictError(
                f"Access to file path '{path}' is blocked by security redaction policy."
            )

        resp = await self._authed_request(
            "GET",
            f"/repos/{owner}/{repo}/contents/{path}",
            installation_id,
            params={"ref": commit_sha},
        )
        if resp.status_code == 404:
            raise NotFoundError(f"File '{path}' not found at commit {commit_sha[:8]}.")
        if resp.status_code != 200:
            raise ServiceUnavailableError(f"Failed to fetch file content for '{path}'.")

        data = resp.json()
        encoding = data.get("encoding")
        content_raw = data.get("content", "")
        if encoding == "base64":
            try:
                decoded = base64.b64decode(content_raw).decode("utf-8", errors="replace")
            except Exception as exc:
                raise ConflictError("Unable to decode file content as UTF-8.") from exc
        else:
            decoded = content_raw

        if redact:
            decoded = redact_untrusted_text(decoded)

        lines = decoded.splitlines()
        if len(lines) > max_lines:
            truncated = "\n".join(lines[:max_lines])
            return f"{truncated}\n... [TRUNCATED at {max_lines} lines by CodexForge policy]"
        return decoded

    async def create_branch(
        self,
        installation_id: int,
        owner: str,
        repo: str,
        branch_name: str,
        commit_sha: str,
    ) -> str:
        """Creates a git ref for a new branch pointing to commit_sha."""
        resp = await self._authed_request(
            "POST",
            f"/repos/{owner}/{repo}/git/refs",
            installation_id,
            json_body={"ref": f"refs/heads/{branch_name}", "sha": commit_sha},
        )
        if resp.status_code == 422:
            return branch_name
        if resp.status_code not in (200, 201):
            raise ServiceUnavailableError(f"Failed to create branch '{branch_name}' on GitHub.")
        return branch_name

    async def create_or_update_file(
        self,
        installation_id: int,
        owner: str,
        repo: str,
        path: str,
        content: str,
        commit_message: str,
        branch: str,
    ) -> dict[str, Any]:
        """Creates or updates a single file in the branch."""
        existing_sha = None
        get_resp = await self._authed_request(
            "GET",
            f"/repos/{owner}/{repo}/contents/{path}",
            installation_id,
            params={"ref": branch},
        )
        if get_resp.status_code == 200:
            existing_sha = get_resp.json().get("sha")

        encoded = base64.b64encode(content.encode("utf-8")).decode("ascii")
        payload: dict[str, Any] = {
            "message": commit_message,
            "content": encoded,
            "branch": branch,
        }
        if existing_sha:
            payload["sha"] = existing_sha

        put_resp = await self._authed_request(
            "PUT",
            f"/repos/{owner}/{repo}/contents/{path}",
            installation_id,
            json_body=payload,
        )
        if put_resp.status_code not in (200, 201):
            raise ServiceUnavailableError(f"Failed to commit file '{path}' to branch '{branch}'.")
        return cast(dict[str, Any], put_resp.json())

    async def create_pull_request(
        self,
        installation_id: int,
        owner: str,
        repo: str,
        title: str,
        body: str,
        head_branch: str,
        base_branch: str = "main",
        draft: bool = True,
    ) -> dict[str, Any]:
        """Creates a draft pull request via GitHub App permissions."""
        payload = {
            "title": title,
            "body": body,
            "head": head_branch,
            "base": base_branch,
            "draft": draft,
        }
        resp = await self._authed_request(
            "POST",
            f"/repos/{owner}/{repo}/pulls",
            installation_id,
            json_body=payload,
        )
        if resp.status_code not in (200, 201):
            raise ServiceUnavailableError("Failed to create GitHub pull request.")
        data = resp.json()
        return {
            "number": data["number"],
            "url": data["html_url"],
            "branch_name": head_branch,
        }

    async def get_repository_archive(
        self,
        installation_id: int,
        owner: str,
        repo: str,
        commit_sha: str,
        *,
        max_bytes: int = 26_214_400,
    ) -> bytes:
        """Download a bounded archive for a pinned commit without leaking auth on redirect."""
        token = await self.get_installation_access_token(installation_id)
        headers = {
            "Authorization": f"token {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        url = f"https://api.github.com/repos/{owner}/{repo}/tarball/{commit_sha}"
        client = self._client or httpx.AsyncClient(timeout=30.0, trust_env=False)
        try:
            resp: httpx.Response | None = None
            for attempt in range(2):
                try:
                    resp = await client.get(url, headers=headers, follow_redirects=False)
                    if resp.status_code in {301, 302, 303, 307, 308}:
                        location = resp.headers.get("location", "")
                        parsed = urlsplit(location)
                        hostname = (parsed.hostname or "").lower()
                        if parsed.scheme != "https" or not (
                            hostname == "codeload.github.com"
                            or hostname.endswith(".githubusercontent.com")
                            or hostname == "github.com"
                        ):
                            raise ServiceUnavailableError(
                                "GitHub returned an untrusted archive redirect location."
                            )
                        resp = await client.get(location, follow_redirects=False)
                    break
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    if attempt == 1:
                        raise ServiceUnavailableError(
                            f"GitHub archive download failed: {type(exc).__name__}"
                        ) from exc
            if resp is None:
                raise ServiceUnavailableError("GitHub archive download did not produce a response.")
            if resp.status_code == 404:
                raise NotFoundError(
                    f"Archive for {owner}/{repo}@{commit_sha[:8]} was not found on GitHub."
                )
            if resp.status_code != 200:
                raise ServiceUnavailableError(
                    f"Failed to download repository archive (status {resp.status_code})."
                )
            archive_bytes = resp.content
            if len(archive_bytes) > max_bytes:
                raise ConflictError(
                    f"Repository archive exceeds the {max_bytes} byte sandbox snapshot limit."
                )
            return archive_bytes
        finally:
            if self._client is None:
                await client.aclose()
