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

# collectstatic needs the mandatory settings; the inline values satisfy
# the build and the container environment overrides them at runtime.
RUN SECRET_KEY=build \
    ALLOWED_HOSTS=build \
    FROM_EMAIL=build@example.com \
    REDIS_URL=redis://localhost:6379/0 \
    DJANGO_SETTINGS_MODULE=feedhq.settings \
    python manage.py collectstatic --noinput

# Run as an unprivileged user; MEDIA_ROOT is mounted as a volume at
# runtime, create it so the volume inherits the ownership.
RUN useradd -m feedhq \
    && mkdir -p media \
    && chown -R feedhq:feedhq /app
USER feedhq

EXPOSE 8000
CMD ["gunicorn", "feedhq.wsgi:application"]
