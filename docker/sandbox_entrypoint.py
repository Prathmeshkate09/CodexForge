from __future__ import annotations

import os
import subprocess
import sys
import tarfile

PROFILES: dict[str, list[str]] = {
    "python-ruff": ["ruff", "check", "--no-cache", "."],
    "python-pytest": [
        "pytest",
        "-q",
        "--basetemp=/tmp/pytest",
        "-o",
        "cache_dir=/tmp/pytest_cache",
    ],
    "python-mypy": ["mypy", "--cache-dir=/tmp/mypy_cache", "."],
}


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in PROFILES:
        print("Invalid sandbox check profile.", file=sys.stderr)
        return 2

    profile = sys.argv[1]
    with tarfile.open(fileobj=sys.stdin.buffer, mode="r:gz") as tf:
        tf.extractall("/workspace", filter="data")

    env = {
        "PATH": os.environ.get("PATH", "/opt/sandbox-venv/bin:/usr/local/bin:/usr/bin:/bin"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        "HOME": "/tmp",  # noqa: S108 - ephemeral container tmpfs
        "PYTHONPATH": "/workspace/src:/workspace",
        "RUFF_CACHE_DIR": "/tmp/ruff_cache",  # noqa: S108 - ephemeral container tmpfs
        "MYPY_CACHE_DIR": "/tmp/mypy_cache",  # noqa: S108 - ephemeral container tmpfs
    }
    # Allowlisted argv profile only inside air-gapped --network=none container
    proc = subprocess.run(PROFILES[profile], cwd="/workspace", env=env, check=False)  # noqa: S603
    return int(proc.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
