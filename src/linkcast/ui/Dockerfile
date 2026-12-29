# The one recipe of the two services of the web page (#15): the build argument
# SERVICE (frontend or backend) chooses which. Built with src/linkcast/ui/cloudbuild.yaml
# from the repository root, once per image (linkcast-ui and linkcast-ui-api).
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
# The page offers the extension of the same commit as a zip (#262).
COPY chrome-extension ./chrome-extension
ENV PYTHONPATH=/app/src

RUN useradd --system --no-create-home linkcast
USER linkcast

ARG SERVICE
ENV UI_SERVICE=$SERVICE

# Cloud Run sets PORT. No access log: the service writes its own, without addresses.
CMD exec gunicorn --log-level info --no-control-socket --bind "0.0.0.0:${PORT:-8080}" --workers 1 --threads 8 --timeout 300 "linkcast.ui.${UI_SERVICE:?SERVICE was not set at build time}.app:create_app()"
