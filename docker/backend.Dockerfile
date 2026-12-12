# Orquestarr backend: FastAPI + frontend React compilado + SQLite.

# ---- Etapa 1: compilar el frontend ----
FROM node:22-bookworm-slim AS frontend
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---- Etapa 2: backend ----
FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/tmp \
    ORQ_MUSIC_ROOT=/music \
    ORQ_DATA_ROOT=/data \
    ORQ_FRONTEND_DIR=/app/frontend

# ffmpeg/ffprobe: duración de respaldo y transcodificación para el reproductor (p. ej. WMA)
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg tini \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY backend/requirements.lock /app/requirements.lock
RUN pip install -r requirements.lock
COPY backend/app /app/app
COPY backend/tests /app/tests
COPY backend/requirements-dev.lock /app/requirements-dev.lock
COPY --from=frontend /src/dist /app/frontend

EXPOSE 8080
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "app.main"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=4).status==200 else 1)"
