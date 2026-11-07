# Python 3.12 + FFmpeg 6.1 (Ubuntu 24.04). Used for content generation and the viewers.
FROM ubuntu:24.04
RUN apt-get update && apt-get install -y --no-install-recommends \
      python3 python3-venv ffmpeg ca-certificates && rm -rf /var/lib/apt/lists/*
RUN python3 -m venv /venv
COPY requirements.txt /tmp/requirements.txt
RUN /venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt
ENV PATH=/venv/bin:$PATH PYTHONPATH=/work/src PYTHONUNBUFFERED=1
WORKDIR /work
