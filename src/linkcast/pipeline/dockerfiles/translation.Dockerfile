# The translation step. Built with src/linkcast/pipeline/cloudbuild.yaml from the repository root.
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

# Cloud Run sets PORT. The service refuses to start without ENVIRONMENT,
# MOCK_STEPS and PIPELINE_BUCKET; a step not in MOCK_STEPS also needs its real-step
# variables (GOOGLE_CLOUD_PROJECT, TTS_VOICE, FEED_BUCKET, FEED_PREFIX).
CMD exec gunicorn --log-level info --no-control-socket --bind "0.0.0.0:${PORT:-8080}" --workers 1 --threads 8 --timeout 600 "linkcast.pipeline.translation:create_app()"
