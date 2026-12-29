# The image of every pipeline step: the step is chosen at deploy time with the variable STEP
# (extraction, rewrite, audio, mp3 or feed). Built once with src/linkcast/pipeline/cloudbuild.yaml
# from the repository root.
FROM python:3.13.18-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f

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

# Cloud Run sets PORT and pipeline-deploy.sh sets STEP. Each step module says in its
# error message which variables it is missing at start.
CMD exec gunicorn --log-level info --no-control-socket --bind "0.0.0.0:${PORT:-8080}" --workers 1 --threads 8 --timeout 600 "linkcast.pipeline.${STEP:?STEP is not set}:create_app()"
