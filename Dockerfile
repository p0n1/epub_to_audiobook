FROM --platform=$BUILDPLATFORM node:26.15.0-slim AS frontend
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src/ ./src/
RUN npm run build

FROM python:3.15-slim-trixie AS deps
COPY --from=ghcr.io/astral-sh/uv:0.9.21 /uv /usr/local/bin/uv
WORKDIR /deps
COPY pyproject.toml uv.lock ./
RUN uv export --locked --extra ui --no-dev --no-emit-project -o /tmp/requirements.txt

FROM python:3.15-slim-trixie
ENV PYTHONUNBUFFERED=1

# Keep application sources separate from user files mounted at /app.
WORKDIR /app_src

# Install system dependencies
RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

COPY --from=deps /tmp/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && rm -f requirements.txt

COPY pyproject.toml LICENSE README.md main.py main_ui.py ./
COPY audiobook_generator/ ./audiobook_generator/
COPY --from=frontend /audiobook_generator/server/static/ ./audiobook_generator/server/static/
COPY entrypoint.sh /entrypoint.sh
RUN pip install --no-cache-dir --no-deps . && \
    rm -rf /app_src/build /app_src/epub_to_audiobook.egg-info && \
    useradd --create-home --uid 1000 appuser && \
    install -d -o appuser -g appuser /app /app/logs /app/.eta_server /app/audiobook_output /home/appuser/.cache && \
    chmod -R a+rX /app_src && chmod 755 /entrypoint.sh

ENV HOME=/home/appuser
WORKDIR /app
USER appuser
ENTRYPOINT ["/entrypoint.sh"]
