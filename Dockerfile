# ═══════════════════════════════════════════════════════════════
# QMesha v1.0 — Production Dockerfile
# Multi-stage build for minimal production image
# ═══════════════════════════════════════════════════════════════

# ── Stage 1: Builder ──────────────────────────────────────────
FROM python:3.14-slim as builder

WORKDIR /build

# Install build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

# ── Stage 2: Production ──────────────────────────────────────
FROM python:3.14-slim as production

# Security: run as non-root
RUN groupadd -r qmesha && useradd -r -g qmesha -d /app -s /sbin/nologin qmesha

WORKDIR /app

# Copy installed packages from builder
COPY --from=builder /install /usr/local

# Copy application code
COPY qmesha/ ./qmesha/
COPY templates/ ./templates/
COPY pyproject.toml README.md ./

# Install the package itself
RUN pip install --no-cache-dir -e .

# Create necessary directories
RUN mkdir -p /app/data /app/logs /app/.chroma_db \
    && chown -R qmesha:qmesha /app

# Switch to non-root user
USER qmesha

# Environment
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    QMESHA_LOG_LEVEL=INFO \
    QMESHA_MCP_SERVER_HOST=0.0.0.0 \
    QMESHA_MCP_SERVER_PORT=8402

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD python -c "import httpx; r = httpx.get('http://localhost:8402/health'); r.raise_for_status()" || exit 1

# Expose MCP server port
EXPOSE 8402

# Default command: run the MCP server
CMD ["python", "-m", "qmesha.mcp_servers.qmesha_platform_server"]
