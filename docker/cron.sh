#!/bin/sh
# Scheduled jobs without a cron daemon: once a minute, run what is due.
#   sync_vumelk     every 2 minutes
#   send_reminders  every 10 minutes
#   billing_tick    every 10 minutes
num() { v=${1#0}; echo "${v:-0}"; }
run() { python manage.py "$1" || echo "$(date -Is) $1 failed"; }
while true; do
  m=$(num "$(date +%M)")
  [ $((m % 2)) -eq 0 ] && run sync_vumelk
  if [ $((m % 10)) -eq 0 ]; then run send_reminders; run billing_tick; fi
  sleep $((60 - $(num "$(date +%S)")))
done
