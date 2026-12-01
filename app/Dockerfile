# Point 3: one locked, reproducible image. Same image locally and on Render.
# Build from the repo root:  docker build -f app/Dockerfile -t northstar .
FROM python:3.13.17-slim

# Get the uv tool from its official image
COPY --from=ghcr.io/astral-sh/uv:0.13.5 /uv /bin/uv

WORKDIR /app

# Install the exact versions from uv.lock (--locked fails if the lock file is out of date).
# Copying these two files first lets Docker cache this slow step between builds.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

# Then copy our code. Secrets (.env) are NOT copied: see .dockerignore.
COPY app ./app

# Don't run as root
RUN useradd --create-home appuser && mkdir -p app/generated && chown appuser app/generated
USER appuser

# Render tells the app which port to use via $PORT; default to 8000 locally.
ENV PORT=8000
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MODEL_PROVIDER=dry
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD .venv/bin/python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.getenv('PORT', '8000') + '/health', timeout=2)"
# "exec" makes uvicorn the main process, so stop signals from Docker/Render reach it.
CMD ["sh", "-c", "exec .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
