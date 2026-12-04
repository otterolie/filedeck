FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ffmpeg \
        imagemagick \
        p7zip-full \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY server.py index.html ./
COPY static ./static

ENV FILEDECK_HOST=0.0.0.0 \
    FILEDECK_PORT=8787 \
    FILEDECK_ROOT=/inbox \
    FILEDECK_DATA_DIR=/data \
    PYTHONUNBUFFERED=1

VOLUME ["/inbox", "/data"]
EXPOSE 8787

CMD ["python3", "/app/server.py"]
