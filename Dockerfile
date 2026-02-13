# =============================================================================
# OpenClaw Python — Dockerfile
# =============================================================================
# A Dockerfile is a recipe for creating a "container" — a lightweight,
# portable, self-contained environment that runs your application.
#
# WHY DOCKER?
# Imagine you build this app on your Mac. Your friend wants to run it on
# Linux. Without Docker, they'd need to:
#   1. Install Python 3.11+
#   2. Install all dependencies
#   3. Configure everything
#   4. Hope nothing breaks due to OS differences
#
# With Docker, they just run: docker compose up
# And everything works exactly like on your machine.
#
# HOW THIS DOCKERFILE WORKS:
# 1. Start from a Python 3.11 base image (pre-built, from Docker Hub)
# 2. Copy our project files into the container
# 3. Install dependencies
# 4. Set the startup command
#
# MULTI-STAGE BUILD:
# We use two stages to keep the final image small:
#   Stage 1 ("builder"): Install all build tools + dependencies
#   Stage 2 ("runtime"): Copy only what's needed to run
# =============================================================================

# --- Stage 1: Builder ---
FROM python:3.11-slim AS builder

WORKDIR /app

# Install build dependencies (gcc, etc. needed for some Python packages)
RUN apt-get update && \
    apt-get install -y --no-install-recommends gcc && \
    rm -rf /var/lib/apt/lists/*

# Copy dependency definition first (for Docker layer caching)
# Docker caches each step. If pyproject.toml hasn't changed,
# Docker skips the pip install step (saves minutes on rebuilds).
COPY pyproject.toml .

# Install Python dependencies
RUN pip install --no-cache-dir --prefix=/install .

# --- Stage 2: Runtime ---
FROM python:3.11-slim

WORKDIR /app

# Copy installed packages from builder stage
COPY --from=builder /install /usr/local

# Copy application code
COPY openclaw/ ./openclaw/

# Create a non-root user (security best practice)
RUN useradd --create-home --shell /bin/bash openclaw
USER openclaw

# Create config directory
RUN mkdir -p /home/openclaw/.openclaw-py

# Expose the gateway port
EXPOSE 18789

# Health check — Docker will restart the container if this fails
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD python -c "import httpx; httpx.get('http://localhost:18789/health')" || exit 1

# Default command: start the gateway
# Bind to 0.0.0.0 inside Docker (so it's accessible from outside the container)
CMD ["python", "-m", "openclaw", "gateway", "--host", "0.0.0.0"]
