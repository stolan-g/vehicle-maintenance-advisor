FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

WORKDIR /app

# Create non-root user for hardened Cloud Run execution.
RUN groupadd --system appuser && useradd --system --gid appuser --create-home appuser

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && \
    python3 -c "import greenlet, sqlalchemy.ext.asyncio, aiosqlite, google.adk, google.cloud.modelarmor_v1, structlog, opentelemetry.exporter.otlp.proto.http"

COPY data ./data
COPY vehicle_advisor ./vehicle_advisor
COPY eval ./eval
COPY server.py .

RUN chown -R appuser:appuser /app
USER appuser

EXPOSE 8080

CMD ["sh", "-c", "uvicorn server:app --host 0.0.0.0 --port ${PORT:-8080}"]
