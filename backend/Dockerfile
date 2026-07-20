FROM python:3.11-slim

# psycopg2-binary/cryptography need libpq/OpenSSL runtime libs; python3-saml's
# xmlsec dependency dynamically links the system libxmlsec1/libxml2 shared
# libraries even when installed from a wheel (they're deliberately not
# vendored into the wheel — bundling OpenSSL statically would mean losing
# the OS's own security patches for it), so those runtime libs are required
# regardless. The -dev headers/pkg-config/build-essential are a fallback in
# case pip has to build xmlsec from source for this exact glibc/Python
# combination instead of finding a matching wheel — most of the rest of
# requirements.txt ships plain manylinux wheels and needs no compiler at all.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libpq5 \
        libxml2 \
        libxmlsec1 \
        libxmlsec1-openssl \
        libxml2-dev \
        libxmlsec1-dev \
        pkg-config \
        build-essential \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# OPTIONAL: to build an image that can connect to Snowflake/BigQuery, also copy
# and install the cloud-warehouse extras. Left OUT of the default image on
# purpose (large, conflict-prone dependency trees; drivers are lazy-imported so
# the app runs fine without them). To enable, uncomment:
#   COPY requirements-cloud.txt .
#   RUN pip install --no-cache-dir -r requirements-cloud.txt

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
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers ${WEB_CONCURRENCY:-1}"]
