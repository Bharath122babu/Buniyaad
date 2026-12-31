# One image with the built frontend and the backend, serving everything on port 8000.
#   docker build -t founders-factory .
#   docker run --rm -p 8000:8000 -v ff-data:/data founders-factory
FROM node:22-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim
ENV FF_ENV=production PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    FF_STATIC_DIR=/app/web FF_DATABASE_URL=sqlite:////data/founders_factory.db
WORKDIR /app
COPY backend/pyproject.toml ./
COPY backend/ff ./ff
COPY backend/sovereign ./sovereign
COPY backend/examples ./examples
RUN pip install --no-cache-dir . && useradd -m ff && mkdir -p /data && chown ff /data
COPY --from=web /web/dist ./web
USER ff
VOLUME /data
EXPOSE 8000
CMD ["uvicorn", "ff.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
