#!/bin/sh
# web    migrations, then gunicorn
# worker queue of changes sent to Vumelk
# cron   scheduled jobs (docker/cron.sh)
# other  any manage.py command, e.g. "createsuperuser"
set -e
case "$1" in
  web)
    python manage.py migrate --noinput
    exec gunicorn config.wsgi:application --bind 0.0.0.0:8001 \
      --workers "${GUNICORN_WORKERS:-3}" --threads "${GUNICORN_THREADS:-2}" \
      --timeout "${GUNICORN_TIMEOUT:-300}" --max-requests 1000 --max-requests-jitter 100 \
      --access-logfile - --forwarded-allow-ips "*"
    ;;
  worker) exec python manage.py vumelk_worker ;;
  cron)   exec /app/docker/cron.sh ;;
  *)      exec python manage.py "$@" ;;
esac
