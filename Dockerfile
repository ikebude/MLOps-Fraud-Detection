# Moniguard merchant service: the API, the web app and the scoring model in one image.
# Build:  docker build -t moniguard .
# Run:    see deploy/docker-compose.yml and docs/GOING_LIVE.md
FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MONIGUARD_CONTROL_DB=/var/lib/moniguard/control.db \
    MONIGUARD_DATA_DIR=/var/lib/moniguard/workspaces \
    MONIGUARD_BACKUP_DIR=/var/lib/moniguard/backups \
    MONIGUARD_REQUIRE_SECRETS=1

WORKDIR /app

COPY requirements-service.txt constraints-demo.txt ./
RUN pip install -r requirements-service.txt -c constraints-demo.txt

COPY src/saas ./src/saas
COPY src/inference/scoring.py ./src/inference/scoring.py
COPY src/utils/__init__.py src/utils/feature_engineering.py src/utils/target_features.py ./src/utils/
COPY web ./web
COPY moniguard/models/offline_demo ./moniguard/models/offline_demo

RUN useradd --system --uid 10001 --home /app app \
    && mkdir -p /var/lib/moniguard \
    && chown -R app:app /var/lib/moniguard

USER app
VOLUME ["/var/lib/moniguard"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"

# One process: rate limits are counted in memory (see docs/SECURITY.md).
CMD ["uvicorn", "src.saas.service:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-server-header"]
