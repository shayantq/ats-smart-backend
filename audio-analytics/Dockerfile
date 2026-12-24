FROM python:3.13-slim-bookworm AS runtime_base

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libgomp1 libsndfile1 tini \
    && rm -rf /var/lib/apt/lists/*
RUN groupadd --gid 10001 ats-audio \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin ats-audio
WORKDIR /srv/ats
COPY requirements-audio.txt .
RUN pip install --no-cache-dir -r requirements-audio.txt
COPY app/audio_analytics app/audio_analytics
COPY app/media_pts.py app/
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMBA_NUM_THREADS=1 \
    NUMBA_CACHE_DIR=/tmp/numba HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
USER 10001:10001
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "app.audio_analytics.worker"]

FROM runtime_base AS benchmark
USER root
COPY requirements-audio-benchmark.txt .
RUN pip install --no-cache-dir -r requirements-audio-benchmark.txt
COPY dev/audio_analytics_benchmark.py dev/audio_benchmark_support.py dev/audio_api_isolation.py \
     dev/audio_fixture_verification.py dev/audio_quality_probe.py dev/
USER 10001:10001
CMD ["python", "-m", "dev.audio_analytics_benchmark", "--help"]

FROM runtime_base AS runtime
