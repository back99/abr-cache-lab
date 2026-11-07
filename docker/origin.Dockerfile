FROM nginx:1.27
RUN apt-get update && apt-get install -y --no-install-recommends iproute2 && rm -rf /var/lib/apt/lists/*
COPY docker/origin.conf /etc/nginx/nginx.conf
COPY docker/origin-entrypoint.sh /origin-entrypoint.sh
ENTRYPOINT ["/bin/sh", "/origin-entrypoint.sh"]
