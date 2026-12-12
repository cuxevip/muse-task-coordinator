# Muse Task Coordinator hub (Python stdlib only, no third-party deps)
# Build from repo root: docker build -f deploy/Dockerfile .
# Or via compose: cd deploy && docker compose up -d --build
FROM python:3.12-slim

WORKDIR /app
COPY coordinator /app/coordinator

RUN useradd --system --home /app --shell /usr/sbin/nologin coordinator \
    && mkdir -p /data \
    && chown -R coordinator:coordinator /app /data
USER coordinator

ENV HOST=0.0.0.0 \
    PORT=9529 \
    DB_PATH=/data/coordinator.db
VOLUME ["/data"]
EXPOSE 9529

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9529/health', timeout=3)"

CMD ["python3", "-m", "coordinator.server"]
