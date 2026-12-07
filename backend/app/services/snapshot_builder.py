from __future__ import annotations

import gzip
import io
import tarfile
from pathlib import PurePosixPath

from app.core.errors import ConflictError
from app.core.github_client import is_path_redacted

MAX_FILE_BYTES = 1_048_576
MAX_WORKSPACE_ARCHIVE_BYTES = 26_214_400


def _normalize_relative_path(raw_path: str, *, strip_root_prefix: bool) -> str | None:
    normalized = raw_path.replace("\\", "/").lstrip("./")
    if not normalized or normalized.startswith("/"):
        return None
    parts = [part for part in normalized.split("/") if part and part != "."]
    if strip_root_prefix and len(parts) > 1:
        parts = parts[1:]
    elif strip_root_prefix:
        return None
    if not parts or any(part == ".." for part in parts):
        return None
    if parts[0] == ".git":
        return None
    rel_path = PurePosixPath(*parts).as_posix()
    if is_path_redacted(rel_path):
        return None
    return rel_path


def build_sanitized_workspace_tarball(
    raw_archive: bytes | None,
    *,
    changed_files: dict[str, str],
    base_files: dict[str, str],
    max_file_bytes: int = MAX_FILE_BYTES,
    max_archive_bytes: int = MAX_WORKSPACE_ARCHIVE_BYTES,
) -> tuple[bytes, list[str]]:
    """Build an in-memory, redacted tar.gz workspace with candidate patch edits overlaid."""

    workspace_files: dict[str, bytes] = {}

    if raw_archive is not None:
        try:
            with tarfile.open(fileobj=io.BytesIO(raw_archive), mode="r:*") as source_tar:
                for member in source_tar.getmembers():
                    if not member.isreg():
                        continue
                    if member.size > max_file_bytes:
                        continue
                    rel_path = _normalize_relative_path(member.name, strip_root_prefix=True)
                    if rel_path is None:
                        continue
                    extracted = source_tar.extractfile(member)
                    if extracted is None:
                        continue
                    data = extracted.read(max_file_bytes + 1)
                    if len(data) > max_file_bytes:
                        continue
                    workspace_files[rel_path] = data
        except (tarfile.TarError, gzip.BadGzipFile, EOFError, OSError) as exc:
            raise ConflictError("Downloaded repository archive is invalid or corrupted.") from exc
    else:
        for path, content in base_files.items():
            rel_path = _normalize_relative_path(path, strip_root_prefix=False)
            if rel_path is not None:
                encoded = content.encode("utf-8")
                if len(encoded) <= max_file_bytes:
                    workspace_files[rel_path] = encoded

    for path, content in changed_files.items():
        rel_path = _normalize_relative_path(path, strip_root_prefix=False)
        if rel_path is None:
            raise ConflictError(f"Edited file path '{path}' is blocked from sandbox execution.")
        encoded = content.encode("utf-8")
        if len(encoded) > max_file_bytes:
            raise ConflictError(f"Edited file '{path}' exceeds sandbox file size limit.")
        workspace_files[rel_path] = encoded

    sorted_paths = sorted(workspace_files.keys())
    out_buffer = io.BytesIO()
    with tarfile.open(fileobj=out_buffer, mode="w:gz", compresslevel=6) as dest_tar:
        for rel_path in sorted_paths:
            payload = workspace_files[rel_path]
            info = tarfile.TarInfo(name=rel_path)
            info.size = len(payload)
            info.mode = 0o644
            dest_tar.addfile(info, io.BytesIO(payload))

    archive_bytes = out_buffer.getvalue()
    if len(archive_bytes) > max_archive_bytes:
        raise ConflictError("Sanitized sandbox workspace exceeds maximum archive size.")
    return archive_bytes, sorted_paths
