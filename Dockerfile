FROM node:22-alpine AS web

WORKDIR /app/web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Europe/Rome \
    PYTHONPATH=/app/server

RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata sqlite3 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY server/ ./server/
COPY tools/ ./tools/
COPY --from=web /app/web/dist ./web/dist

RUN useradd --uid 1000 --create-home pvm \
    && usermod -aG dialout pvm
USER pvm

ENV PVM_CONFIG=/data/pvm.toml
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --retries=3 --start-period=20s \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)"]

CMD ["uvicorn", "--app-dir", "server", "pvm.api:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
