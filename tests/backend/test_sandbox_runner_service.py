from __future__ import annotations

import base64
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sandbox_runner import server as sandbox_server  # noqa: E402


@pytest.mark.asyncio
async def test_sandbox_runner_enforces_token_and_hardened_docker_flags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sandbox_server, "SHARED_SECRET", "runner-secret-xyz")
    monkeypatch.setattr(sandbox_server, "SANDBOX_IMAGE", "codexforge-sandbox:local")

    recorded_cmds: list[tuple[str, ...]] = []

    class FakeProc:
        def __init__(self, returncode: int, stdout: bytes) -> None:
            self.returncode = returncode
            self._stdout = stdout

        async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
            return self._stdout, b""

        async def wait(self) -> int:
            return self.returncode

        def kill(self) -> None:
            return None

    async def fake_exec(*args: str, **kwargs: Any) -> FakeProc:
        recorded_cmds.append(args)
        if args[:2] == ("docker", "run"):
            return FakeProc(
                0,
                b"All checks passed! sk-proj-secretvalue1234567890abcdef\n",
            )
        return FakeProc(0, b"")

    monkeypatch.setattr(sandbox_server.asyncio, "create_subprocess_exec", fake_exec)

    archive_b64 = base64.b64encode(b"dummy-tar-bytes").decode("ascii")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=sandbox_server.app),
        base_url="http://sandbox-runner",
    ) as client:
        unauth = await client.post(
            "/v1/run-checks",
            json={
                "profile": "python-ruff",
                "timeout_seconds": 30,
                "workspace_tar_b64": archive_b64,
            },
        )
        assert unauth.status_code == 401

        bad_profile = await client.post(
            "/v1/run-checks",
            headers={"X-Sandbox-Token": "runner-secret-xyz"},
            json={
                "profile": "rm -rf /",
                "timeout_seconds": 30,
                "workspace_tar_b64": archive_b64,
            },
        )
        assert bad_profile.status_code == 422

        ok_resp = await client.post(
            "/v1/run-checks",
            headers={"X-Sandbox-Token": "runner-secret-xyz"},
            json={
                "profile": "python-ruff",
                "timeout_seconds": 30,
                "workspace_tar_b64": archive_b64,
            },
        )
        assert ok_resp.status_code == 200
        body = ok_resp.json()
        assert body["exit_code"] == 0
        assert "[REDACTED_API_KEY]" in body["output"]
        assert "sk-proj-secretvalue" not in body["output"]

    run_cmd = recorded_cmds[0]
    assert "--network=none" in run_cmd
    assert "--read-only" in run_cmd
    assert "--cap-drop=ALL" in run_cmd
    assert "--security-opt=no-new-privileges" in run_cmd
    assert "--pids-limit=64" in run_cmd
    assert "--memory=512m" in run_cmd
    assert "codexforge-sandbox:local" in run_cmd
    assert "python-ruff" in run_cmd
    assert any(cmd[:3] == ("docker", "rm", "-f") for cmd in recorded_cmds)

    # Timeout cleans up container and marks timed_out=True
    async def fake_wait_for(coro: Any, **_kwargs: Any) -> Any:
        coro.close()
        raise TimeoutError()

    monkeypatch.setattr(sandbox_server.asyncio, "wait_for", fake_wait_for)
    monkeypatch.setattr(sandbox_server, "_remove_container", AsyncMock(return_value=None))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=sandbox_server.app),
        base_url="http://sandbox-runner",
    ) as client:
        timeout_resp = await client.post(
            "/v1/run-checks",
            headers={"X-Sandbox-Token": "runner-secret-xyz"},
            json={
                "profile": "python-pytest",
                "timeout_seconds": 10,
                "workspace_tar_b64": archive_b64,
            },
        )
    assert timeout_resp.status_code == 200
    assert timeout_resp.json()["timed_out"] is True
    assert timeout_resp.json()["exit_code"] == 124
