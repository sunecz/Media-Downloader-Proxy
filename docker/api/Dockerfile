FROM python:3.14-slim-bookworm AS builder

COPY --from=ghcr.io/astral-sh/uv:0.12.15 /uv /uvx /usr/local/bin/

WORKDIR /opt/proxy
# Use the base image's Python; keep the venv self-contained (see README).
ENV UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_NO_EDITABLE=1

# Cache deps separately from api/src (see README).
COPY pyproject.toml uv.lock ./
COPY api/pyproject.toml api/pyproject.toml
COPY lib/pyproject.toml lib/pyproject.toml
COPY lib/src lib/src
RUN uv sync --frozen --no-dev --package api --no-install-package api

COPY api/src api/src
RUN uv sync --frozen --no-dev --package api

FROM python:3.14-slim-bookworm

RUN useradd --system --no-create-home --uid 1000 api

WORKDIR /opt/proxy
COPY --from=builder --chown=api:api /opt/proxy/.venv /opt/proxy/.venv

USER api
ENV PATH=/opt/proxy/.venv/bin:$PATH
# Overridable at `docker run` time (see README).
ENV GRANIAN_HOST=0.0.0.0 \
    GRANIAN_PORT=8000 \
    GRANIAN_INTERFACE=asgi \
    GRANIAN_WORKERS=1
EXPOSE 8000
CMD ["granian", "api.app:app"]
