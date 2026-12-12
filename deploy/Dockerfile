# Muse Task Coordinator hub (Python stdlib only, no third-party deps)
# Build from repo root: docker build -f deploy/Dockerfile .
# Or via compose: cd deploy && docker compose up -d --build
# Plain HTTP on 9529: never publish the port directly; bind loopback
# and put an HTTPS reverse proxy in front (see docs/VPS.md).
FROM python:3.12-slim

WORKDIR /app
COPY coordinator /app/coordinator

# Code stays root-owned read-only; the service user can only write /data.
RUN useradd --system --home /data --shell /usr/sbin/nologin coordinator \
    && mkdir -p /data \
    && chown coordinator:coordinator /data && chmod 700 /data
USER coordinator

ENV HOST=0.0.0.0 \
    PORT=9529 \
    DB_PATH=/data/coordinator.db
VOLUME ["/data"]
EXPOSE 9529

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9529/health', timeout=3)"

CMD ["python3", "-m", "coordinator.server"]
