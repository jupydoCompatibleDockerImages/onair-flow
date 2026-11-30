#!/bin/sh
# GUI entrypoint. ONAIR_TRUSTED_PROXIES: addresses of a reverse proxy whose X-Forwarded-For is trusted
# (so the rate limits see the real client). ONAIR_TLS_CERT/ONAIR_TLS_KEY: serve HTTPS directly.
set -e
set -- uvicorn main:app --host 0.0.0.0 --port 3000 --proxy-headers --forwarded-allow-ips "${ONAIR_TRUSTED_PROXIES:-127.0.0.1}"
if [ -n "$ONAIR_TLS_CERT" ]; then set -- "$@" --ssl-certfile "$ONAIR_TLS_CERT" --ssl-keyfile "$ONAIR_TLS_KEY"; fi
exec "$@"
