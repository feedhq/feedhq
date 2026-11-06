FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/app/.venv/bin:$PATH

WORKDIR /app

# python-magic needs the system libmagic shared library
RUN apt-get update \
    && apt-get install -y --no-install-recommends libmagic1 \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir uv

# Runtime dependencies only; install before the code so this layer is
# cached across code changes. feedhq/ is needed because uv sync also
# installs the project itself.
COPY pyproject.toml uv.lock feedhq/ ./
RUN uv sync --locked --no-group dev

COPY . .
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

# Run as an unprivileged user; MEDIA_ROOT and STATIC_ROOT are mounted as
# volumes at runtime, create them so the volumes inherit the ownership.
RUN useradd -m feedhq \
    && mkdir -p media static \
    && chown -R feedhq:feedhq /app \
    && chmod +x /usr/local/bin/entrypoint.sh
USER feedhq

EXPOSE 8000
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["web"]
