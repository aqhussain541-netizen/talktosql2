FROM python:3.11-slim

# psycopg2-binary/cryptography need libpq/OpenSSL runtime libs at minimum; the
# rest of requirements.txt ships manylinux wheels so no compiler is needed.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libpq5 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

# Runs as a non-root user — this container never needs root, and the customer
# DB credentials/session keys it handles shouldn't run with more privilege
# than necessary.
RUN useradd --create-home --uid 1000 appuser
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health', timeout=3)" || exit 1

# --workers 1 by default: the in-memory rate limiter isn't safe across
# multiple processes (see app/rate_limiter.py). Set REDIS_URL (docker-compose.yml
# does this) before raising WEB_CONCURRENCY beyond 1.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers ${WEB_CONCURRENCY:-1}"]
