FROM ubuntu/squid:6.6-24.04_beta

COPY --from=ghcr.io/astral-sh/uv:0.12.15 /uv /uvx /usr/local/bin/

# Local resolver for DNS-through-the-tunnel (see entrypoint.sh).
RUN apt-get update && apt-get install -y --no-install-recommends \
    unbound ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/proxy
# proxy user can't reach uv's default /root/.local (see README).
ENV UV_PYTHON_INSTALL_DIR=/opt/proxy/.uv-python

# Cache deps separately from squid/src (see README).
COPY pyproject.toml uv.lock ./
COPY squid/pyproject.toml squid/pyproject.toml
COPY lib/pyproject.toml lib/pyproject.toml
COPY lib/src lib/src
RUN uv sync --frozen --no-dev --package squid --no-install-package squid

COPY squid/src squid/src
RUN uv sync --frozen --no-dev --package squid

# Wraps the base image's own /usr/local/bin/entrypoint.sh (untouched,
# different path) - see entrypoint.sh.
COPY docker/squid/entrypoint.sh /opt/proxy/entrypoint.sh
RUN chmod +x /opt/proxy/entrypoint.sh

WORKDIR /
ENTRYPOINT ["/opt/proxy/entrypoint.sh"]
# Base image's default (overriding ENTRYPOINT above reset CMD to empty).
# Without -N, squid daemonizes and its launcher exits right after
# forking - entrypoint.sh then misreads that as a crash.
CMD ["-f", "/etc/squid/squid.conf", "-NYC"]
