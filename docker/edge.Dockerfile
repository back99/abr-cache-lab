# M3 Edge: Varnish from Debian 12 (varnish 7.1).
FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends varnish && rm -rf /var/lib/apt/lists/*
COPY docker/edge-entrypoint.sh /edge-entrypoint.sh
COPY docker/edge.vcl /etc/varnish/edge.vcl
RUN mkdir -p /cache /logs
ENTRYPOINT ["/bin/sh", "/edge-entrypoint.sh"]
