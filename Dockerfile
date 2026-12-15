# syntax=docker/dockerfile:1

# --- Frontend build ---------------------------------------------------------
FROM node:24-alpine AS frontend-build
WORKDIR /web
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# --- Backend runtime --------------------------------------------------------
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend:/app \
    UV_PROJECT_ENVIRONMENT=/opt/venv

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

# Install Python dependencies from the lockfile
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Install Chromium and its system dependencies for Playwright
RUN uv run --no-sync playwright install --with-deps chromium

COPY backend ./backend
COPY fixture_site ./fixture_site

# Built React dashboard served by FastAPI
COPY --from=frontend-build /web/dist ./frontend/dist

RUN mkdir -p /app/data/artifacts

EXPOSE 8000
CMD ["uv", "run", "--no-sync", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
