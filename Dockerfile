FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf8

# Create a non-root user
RUN groupadd -r appuser && useradd -r -g appuser appuser

# Install dependencies
RUN apt-get update -y && \
    apt-get install --no-install-recommends -y \
    build-essential \
    libmariadb-dev-compat \
    libmariadb-dev \
    git \
    pkg-config && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# The lock file holds the exact versions the tests pass with (CI installs the same file). --no-deps: it
# already lists every package, and pip's resolver refuses one pair in it that works (see .github/workflows).
COPY requirements-lock.txt .
RUN pip install --upgrade pip && \
    pip install --no-cache-dir --no-deps -r requirements-lock.txt

COPY . .

# Change ownership to non-root user
# logs and app-data are mount points; made here so they exist and are writable without a volume too.
RUN mkdir -p /app/logs /app/app-data && chown -R appuser:appuser /app

ENV PLANZ_LOG_DIR=/app/logs

USER appuser

CMD ["python", "app.py"]