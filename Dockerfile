# syntax=docker/dockerfile:1

# 1. Build the web client.
FROM node:22-slim AS web
WORKDIR /src
RUN corepack enable
COPY apps/web/package.json apps/web/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY apps/web/ ./
RUN pnpm typecheck && pnpm build

# 2. Install the API into a virtual environment. The repository layout is kept, so the
#    app finds docs/ and apps/web/dist/ exactly where it does in a checkout.
FROM python:3.12-slim AS api
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never
WORKDIR /app/apps/api
COPY apps/api/pyproject.toml apps/api/uv.lock apps/api/.python-version ./
RUN uv sync --frozen --no-dev --no-install-project
COPY apps/api/rs3_workbench ./rs3_workbench
RUN uv sync --frozen --no-dev

# 3. A current SQLite. The one in the Python image predates the fix for a rare corruption bug
#    in WAL mode (https://sqlite.org/wal.html#the_wal_reset_bug). The checksum is of the file
#    whose SHA3-256 is published on https://sqlite.org/download.html.
FROM python:3.12-slim AS sqlite
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev
ADD --checksum=sha256:1d9c4569215c99f8e8e1c4a8aa405a89105de45bb1ce010a6bfba9dfa74049e8 \
    https://sqlite.org/2026/sqlite-autoconf-3550000.tar.gz /src/sqlite.tar.gz
WORKDIR /src
RUN tar -xzf sqlite.tar.gz --strip-components=1 \
    && gcc -O2 -fPIC -shared -Wl,-soname,libsqlite3.so.0 -o /libsqlite3.so.0 sqlite3.c \
        -DSQLITE_THREADSAFE=1 -DSQLITE_ENABLE_FTS5 -DSQLITE_ENABLE_COLUMN_METADATA \
        -DSQLITE_ENABLE_MATH_FUNCTIONS -lm

# 4. Runtime: no Node, no uv, no compiler, no root.
FROM python:3.12-slim
ENV PATH=/app/apps/api/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    RS3WB_MODE=server \
    RS3WB_HOST=0.0.0.0 \
    RS3WB_PORT=8000 \
    RS3WB_DATA_DIR=/data
COPY --from=api /app/apps/api /app/apps/api
COPY --from=sqlite /libsqlite3.so.0 /usr/local/lib/
# Fail the build, not the user's database, if Python would load any other SQLite.
RUN ldconfig && python -c "import sqlite3; \
from rs3_workbench.db.connection import has_wal_reset_fix, verify_fts5; \
assert has_wal_reset_fix(), sqlite3.sqlite_version; \
verify_fts5(sqlite3.connect(':memory:')); print('SQLite', sqlite3.sqlite_version)"
COPY docs/*.yaml docs/maps.json /app/docs/
COPY --from=web /src/dist /app/apps/web/dist
RUN install -d -o 1000 -g 1000 /data
USER 1000:1000
WORKDIR /data
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s CMD \
    ["python", "-c", "import urllib.request as r; r.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"]
CMD ["rs3-workbench"]
