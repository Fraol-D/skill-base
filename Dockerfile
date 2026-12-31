FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir yt-dlp

WORKDIR /app

COPY . /app

EXPOSE 8765

CMD python -m skill_base serve --host 0.0.0.0 --port ${PORT:-8765} --library ${SKILL_BASE_LIBRARY:-/tmp/skill-base-library}
