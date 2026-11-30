from __future__ import annotations

import ast
import json
from datetime import UTC, datetime
from typing import Protocol

import yaml  # type: ignore[import-untyped]

from app.core.github_client import SECRET_CONTENT_PATTERNS, is_path_redacted


class CheckRunner(Protocol):
    """Abstraction for controlled patch verification (static locally, sandboxed at scale)."""

    async def run_checks(
        self,
        *,
        changed_files: dict[str, str],
        base_files: dict[str, str],
    ) -> list[dict[str, str]]: ...


class StaticCheckRunner:
    """In-memory syntax, path-policy, and secret-redaction checks (never runs untrusted code)."""

    async def run_checks(
        self,
        *,
        changed_files: dict[str, str],
        base_files: dict[str, str],
    ) -> list[dict[str, str]]:
        now = datetime.now(UTC).isoformat()
        results: list[dict[str, str]] = []

        if not changed_files:
            results.append(
                {
                    "command_label": "CodexForge patch scope check",
                    "outcome": "not_run",
                    "summary": (
                        "No modified source files were generated for this run; "
                        "only an audit manifest will be created if Gate 2 is approved."
                    ),
                    "completed_at": now,
                }
            )
            return results

        # 1. Path & secret redaction policy check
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

        # 2. Language syntax validation (safe in-memory parsing only)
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

        # 3. Honest reporting for full repository test suite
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
