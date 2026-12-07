# syntax=docker/dockerfile:1.7
FROM ghcr.io/astral-sh/uv:0.6.5 AS uv

FROM python:3.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/opt/sandbox-venv/bin:$PATH"

RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && rm -rf /usr/local/lib/python3.13/site-packages/pip* /usr/local/bin/pip* \
    && groupadd --system --gid 10002 sandbox \
    && useradd --system --uid 10002 --gid sandbox --create-home sandbox

COPY --from=uv /uv /uvx /bin/
RUN uv venv /opt/sandbox-venv \
    && uv pip install --python /opt/sandbox-venv/bin/python --no-cache \
       "pytest>=8.3,<9.0" "ruff>=0.9,<1.0" "mypy>=1.15,<2.0" \
    && rm -f /bin/uv /bin/uvx

COPY docker/sandbox_entrypoint.py /opt/sandbox_entrypoint.py
RUN chmod 0644 /opt/sandbox_entrypoint.py

WORKDIR /workspace
USER 10002:10002
