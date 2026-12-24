FROM scratch AS wheels
FROM python:3.13-slim-bookworm AS base
WORKDIR /srv/ats
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::Retries=3 update \
    && apt-get -o Acquire::Retries=3 install -y --no-install-recommends libgl1 libglib2.0-0 libportaudio2 ffmpeg \
    && rm -rf /var/lib/apt/lists/*
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
COPY requirements-video.txt .
ARG PIP_NO_INDEX=0
RUN --mount=type=bind,from=wheels,target=/wheels \
    pip install --find-links=/wheels --no-cache-dir --only-binary=:all: -r requirements-video.txt \
    && pip check
ENV MPLCONFIGDIR=/tmp/matplotlib MALLOC_ARENA_MAX=2
FROM base AS tests
COPY app/media_pts.py app/
RUN --mount=type=bind,from=wheels,target=/wheels pip install --find-links=/wheels --no-cache-dir pytest==8.4.2
COPY tests/unit/test_video*.py tests/
COPY app/video_analytics/ app/video_analytics/
USER 10001:10001
CMD ["python", "-m", "pytest", "-p", "no:cacheprovider", "-q"]

FROM base AS runtime
COPY app/media_pts.py app/
COPY app/video_analytics/ app/video_analytics/
USER 10001:10001
ENTRYPOINT ["python", "-m", "app.video_analytics"]
