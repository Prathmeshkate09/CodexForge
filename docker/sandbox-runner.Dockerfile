# syntax=docker/dockerfile:1.7
FROM ghcr.io/astral-sh/uv:0.6.5 AS uv

FROM python:3.13-alpine AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/opt/runner-venv/bin:$PATH"

WORKDIR /app

RUN apk update \
    && apk upgrade --no-cache \
    && apk add --no-cache docker-cli \
    && rm -rf /usr/local/lib/python3.13/site-packages/pip* /usr/local/bin/pip*

COPY --from=uv /uv /uvx /bin/
RUN uv venv /opt/runner-venv \
    && uv pip install --python /opt/runner-venv/bin/python --no-cache \
       "fastapi>=0.115,<1.0" "pydantic>=2.10,<3.0" "uvicorn[standard]>=0.34,<1.0" \
    && rm -f /bin/uv /bin/uvx

COPY sandbox_runner ./sandbox_runner

EXPOSE 8090

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "from urllib.request import urlopen; assert urlopen('http://127.0.0.1:8090/health', timeout=3).status == 200"]

CMD ["uvicorn", "sandbox_runner.server:app", "--host", "0.0.0.0", "--port", "8090"]
