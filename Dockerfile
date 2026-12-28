# Trial of #327: a comment only, to try the deploy of a branch to dev. Not to be merged.
FROM python:3.13-slim

RUN pip install --no-cache-dir uv==0.11.17

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

COPY src ./src
ENV PYTHONPATH=/app/src

RUN useradd --system --no-create-home linkcast
USER linkcast

# Cloud Run sets PORT. The feed tokens are per user, in Firestore (#260).
# No access log: it would contain a feed token (the service writes its own log).
# The log level is explicit so that it cannot be raised to debug unnoticed.
CMD exec gunicorn --log-level info --no-control-socket --bind "0.0.0.0:${PORT:-8080}" --workers 1 --threads 4 --timeout 120 "linkcast.app:create_app()"
