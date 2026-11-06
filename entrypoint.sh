#!/bin/sh
set -e

case "$1" in
web)
    python manage.py collectstatic --noinput
    exec gunicorn feedhq.wsgi:application --bind 0.0.0.0:8000 --workers 2 --timeout 120
    ;;
*)
    exec "$@"
    ;;
esac
