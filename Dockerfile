# One small image: the proxy, the dashboard and the CLI.
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    WARDEN_HOST=0.0.0.0 WARDEN_POLICY=/app/policies/default.yaml WARDEN_DB=/app/data/warden.db \
    WARDEN_REPORTS=/app/reports
WORKDIR /app
COPY pyproject.toml README.md ./
COPY warden ./warden
RUN pip install --no-cache-dir . && useradd --create-home app && mkdir -p /app/data && chown app /app/data
COPY policies ./policies
COPY reports ./reports
USER app
EXPOSE 8700
HEALTHCHECK CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8700\")}/health')"
# A host may choose the port (PORT).
CMD ["sh", "-c", "WARDEN_PORT=${PORT:-8700} exec warden serve"]
