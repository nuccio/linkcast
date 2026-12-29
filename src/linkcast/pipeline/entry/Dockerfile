# The image of the entry of the pipeline (linkcast-entry-<env>): the Functions Framework,
# started by gunicorn, with the packages of the group "entry" only. Built with
# src/linkcast/pipeline/entry/cloudbuild.yaml from the repository root.
FROM python:3.13.18-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f

RUN pip install --no-cache-dir uv==0.11.17

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --only-group entry

COPY src ./src
ENV PYTHONPATH=/app/src

RUN useradd --system --no-create-home linkcast
USER linkcast

# Cloud Run sets PORT. No access log: the entry writes its own, without addresses.
CMD exec gunicorn --log-level info --no-control-socket --bind "0.0.0.0:${PORT:-8080}" --workers 1 --threads 4 --timeout 300 "functions_framework:create_app('entry', '/app/src/linkcast/pipeline/entry/main.py')"
