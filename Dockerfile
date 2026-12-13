# Multi-stage production build for combined React + FastAPI + consolidated worker_host on Render Free Web Service.
FROM node:22-bookworm-slim AS frontend-builder

WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --ignore-scripts

COPY frontend/ ./
COPY tests/fixtures/ /app/tests/fixtures/
COPY docs/phase-6.6-handoff.md /app/docs/phase-6.6-handoff.md
RUN npm run build

FROM python:3.14-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    SERVE_FRONTEND=true \
    FRONTEND_DIST_DIR=/app/frontend/dist

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 appuser

WORKDIR /app
COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt

COPY backend/app /app/backend/app
COPY scripts/cloud_entrypoint.py /app/scripts/cloud_entrypoint.py
COPY --from=frontend-builder /app/frontend/dist /app/frontend/dist

RUN chown -R appuser:appuser /app
USER appuser

EXPOSE 8000
CMD ["python", "/app/scripts/cloud_entrypoint.py"]
