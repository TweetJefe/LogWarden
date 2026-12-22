FROM python:3.12-slim-bookworm AS base
WORKDIR /app

FROM base AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-default-groups --no-install-project --no-python-downloads

FROM builder AS worker-builder
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-default-groups --group worker --no-install-project --no-python-downloads

FROM base AS runtime
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN groupadd --system logwarden && useradd --system --gid logwarden --create-home logwarden
USER logwarden

FROM runtime AS worker
USER root
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
USER logwarden
COPY --from=worker-builder /app/.venv /app/.venv
COPY logwarden/ ./logwarden/
CMD ["celery", "-A", "logwarden.workers.celery_app:app", "worker", "--concurrency=2", "-l", "INFO"]

FROM runtime AS api
COPY --from=builder /app/.venv /app/.venv
COPY alembic.ini ./
COPY migrations/ ./migrations/
COPY logwarden/ ./logwarden/
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "logwarden.main:app", "--host", "0.0.0.0", "--port", "8000"]
