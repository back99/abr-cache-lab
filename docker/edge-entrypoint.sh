#!/bin/sh
# Start Varnish with this run's cache size, log the used cache bytes every second,
# and write one log line per request.
set -e
mkdir -p /logs /cache
N=/var/lib/varnish/edge
varnishd -n "$N" -a :80 -f /etc/varnish/edge.vcl \
  -s edge=file,/cache/storage.bin,"${CACHE_KB:-10240}k" \
  -p default_ttl=86400 -p default_grace=0 -p default_keep=0 \
  -p nuke_limit=1000 -p lru_interval=0
( while true; do
    echo "$(date +%s) $(varnishstat -n "$N" -1 -f SMF.edge.g_bytes | awk '{print int($2/1024)}')"
    sleep 1
  done ) >> /logs/cache_size.log &
# fields: time, request id, url, HIT/MISS, status, bytes, duration (us)
exec varnishncsa -n "$N" -F '%{%s}t %{X-Req-Id}i %U %{X-Cache}o %s %b %D' -w /logs/edge.log
