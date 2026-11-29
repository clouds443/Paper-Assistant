# Isolated OCR service. PaddleOCR/PP-StructureV3 stays in its own image so the
# API/worker images keep their current dependency closure.
FROM python:3.11-slim-bookworm

# Optional mirrors: same arguments as the main Dockerfile.
ARG PIP_INDEX_URL=https://pypi.org/simple
ARG PIP_TRUSTED_HOST=
ARG APT_MIRROR=
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_TRUSTED_HOST=${PIP_TRUSTED_HOST} \
    OCR_ENGINE=pp-structurev3 \
    OCR_DEVICE=cpu \
    HF_HOME=/models \
    PADDLE_PDX_CACHE_HOME=/models

# libgomp1: OpenMP runtime used by Paddle; libgl1/libglib2.0-0: OpenCV runtime.
RUN if [ -n "$APT_MIRROR" ]; then \
        sed -i "s|http://deb.debian.org|$APT_MIRROR|g" /etc/apt/sources.list.d/debian.sources; \
    fi \
    && apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10002 --create-home ocr

WORKDIR /app
COPY services/ocr/requirements.txt /app/requirements.txt
RUN python -m pip install --no-cache-dir --only-binary=:all: -r /app/requirements.txt

COPY services/ocr/app.py services/ocr/light_engine.py /app/
RUN mkdir -p /models && chown -R ocr:ocr /models /app
USER ocr
EXPOSE 8090
CMD ["python", "-m", "uvicorn", "app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8090"]