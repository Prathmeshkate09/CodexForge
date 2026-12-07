from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hmac
import os
import re
import uuid
from typing import Annotated, Literal

from fastapi import FastAPI, Header, HTTPException, status
from pydantic import BaseModel, Field

SANDBOX_IMAGE = os.environ.get("SANDBOX_IMAGE", "codexforge-sandbox:local")
SHARED_SECRET = os.environ.get("SANDBOX_RUNNER_SHARED_SECRET", "").strip()
MAX_ARCHIVE_BYTES = 26_214_400

PROFILE_NAMES = Literal["python-ruff", "python-pytest", "python-mypy"]

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{20,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"), "[REDACTED_GOOGLE_API_KEY]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
)

app = FastAPI(title="CodexForge Internal Sandbox Runner", version="0.1.0")


class SandboxCheckRequest(BaseModel):
    profile: PROFILE_NAMES
    timeout_seconds: int = Field(default=60, ge=5, le=300)
    workspace_tar_b64: str = Field(min_length=4, max_length=36_000_000)


class SandboxCheckResponse(BaseModel):
    profile: PROFILE_NAMES
    exit_code: int
    timed_out: bool = False
    output: str = ""


def _scrub_output(raw: str) -> str:
    clean = raw
    for pattern, replacement in _SECRET_PATTERNS:
        clean = pattern.sub(replacement, clean)
    return clean[-4000:]


async def _remove_container(container_name: str) -> None:
    proc = await asyncio.create_subprocess_exec(
        "docker",
        "rm",
        "-f",
        container_name,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    with contextlib.suppress(Exception):
        await asyncio.wait_for(proc.wait(), timeout=10.0)


async def run_sandbox_container(
    *,
    profile: PROFILE_NAMES,
    archive_bytes: bytes,
    timeout_seconds: int,
) -> SandboxCheckResponse:
    container_name = f"codexforge-sbx-{uuid.uuid4().hex[:12]}"
    cmd = [
        "docker",
        "run",
        "--rm",
        "-i",
        "--name",
        container_name,
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=64",
        "--memory=512m",
        "--cpus=1.0",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=64m,uid=10002,gid=10002",  # noqa: S108 - container tmpfs flag
        "--tmpfs",
        "/workspace:rw,nosuid,size=64m,uid=10002,gid=10002",
        "--workdir",
        "/workspace",
        "--user",
        "10002:10002",
        SANDBOX_IMAGE,
        "python",
        "/opt/sandbox_entrypoint.py",
        profile,
    ]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    timed_out = False
    try:
        stdout_bytes, _ = await asyncio.wait_for(
            proc.communicate(input=archive_bytes),
            timeout=float(timeout_seconds),
        )
        exit_code = int(proc.returncode or 0)
    except TimeoutError:
        timed_out = True
        exit_code = 124
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        stdout_bytes, _ = await proc.communicate()
    finally:
        await _remove_container(container_name)

    output = _scrub_output(stdout_bytes.decode("utf-8", errors="replace"))
    return SandboxCheckResponse(
        profile=profile,
        exit_code=exit_code,
        timed_out=timed_out,
        output=output,
    )


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "codexforge-sandbox-runner"}


@app.post("/v1/run-checks", response_model=SandboxCheckResponse)
async def run_checks_endpoint(
    payload: SandboxCheckRequest,
    x_sandbox_token: Annotated[str | None, Header(alias="X-Sandbox-Token")] = None,
) -> SandboxCheckResponse:
    if SHARED_SECRET:
        if x_sandbox_token is None or not hmac.compare_digest(x_sandbox_token, SHARED_SECRET):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid sandbox runner token.",
            )
    try:
        archive_bytes = base64.b64decode(payload.workspace_tar_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="workspace_tar_b64 is not valid base64.",
        ) from exc
    if not archive_bytes or len(archive_bytes) > MAX_ARCHIVE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Sandbox workspace tarball exceeds permitted size.",
        )
    return await run_sandbox_container(
        profile=payload.profile,
        archive_bytes=archive_bytes,
        timeout_seconds=payload.timeout_seconds,
    )
