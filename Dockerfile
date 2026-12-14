FROM --platform=$BUILDPLATFORM node:22-slim AS frontend
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src/ ./src/
RUN npm run build

FROM python:3.11-slim-trixie
ENV PYTHONUNBUFFERED=1

# Keep application sources separate from user files mounted at /app.
WORKDIR /app_src

# Install system dependencies
RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

# Copy only the requirements first to leverage Docker layer caching
COPY requirements.txt ./

# Install Python dependencies
RUN pip install --no-cache-dir -r requirements.txt

COPY pyproject.toml LICENSE README.md main.py main_ui.py ./
COPY audiobook_generator/ ./audiobook_generator/
COPY --from=frontend /audiobook_generator/server/static/ ./audiobook_generator/server/static/
COPY entrypoint.sh /entrypoint.sh
RUN pip install --no-cache-dir --no-deps . && \
    useradd --create-home --uid 1000 appuser && \
    install -d -o appuser -g appuser /app /app/logs /home/appuser/.cache && \
    chmod -R a+rX /app_src && chmod 755 /entrypoint.sh

ENV HOME=/home/appuser
WORKDIR /app
USER appuser
ENTRYPOINT ["/entrypoint.sh"]
