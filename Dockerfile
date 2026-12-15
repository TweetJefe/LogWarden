FROM python:3.12-slim-bookworm AS base
WORKDIR /app

FROM base AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-default-groups --no-install-project --no-python-downloads

FROM base AS api
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN groupadd --system logwarden && useradd --system --gid logwarden --create-home logwarden
COPY --from=builder /app/.venv /app/.venv
COPY alembic.ini ./
COPY migrations/ ./migrations/
COPY logwarden/ ./logwarden/

USER logwarden
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "logwarden.main:app", "--host", "0.0.0.0", "--port", "8000"]
