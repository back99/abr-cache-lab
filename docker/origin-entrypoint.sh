#!/bin/sh
# Add a fixed delay on the origin link (netem), then start nginx.
set -e
mkdir -p /logs
if [ "${ORIGIN_DELAY_MS:-50}" != "0" ]; then
  if tc qdisc replace dev eth0 root netem delay "${ORIGIN_DELAY_MS:-50}ms" rate "${ORIGIN_RATE:-1gbit}" limit 100000; then
    echo "netem ok: $(tc qdisc show dev eth0)" > /logs/netem.txt
  else
    echo "NETEM FAILED (see docs: use ORIGIN_DELAY_MS=0 with the python origin fallback)" > /logs/netem.txt
    exit 1
  fi
else
  echo "netem off" > /logs/netem.txt
fi
exec nginx -g 'daemon off;'
