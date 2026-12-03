# syntax=docker/dockerfile:1.7
#
# Worker image: detector + classifier + persistence + RTSP ingest. Two flavours:
#   cuda (default)  nvidia/cuda 12.4 runtime + cu124 torch; production on a GPU host
#                   (`docker run --gpus`, compose profile gpu).
#   cpu             python:3.11-slim + CPU torch; development on a laptop and CI
#                   (`--target cpu`, compose profile cpu). Slow, same code.
# No weights in either: the entrypoint fetches them from MODELS_URL (file:///data/models,
# s3://... on AWS) into /data/models at start, unless they are already there -- a
# bind-mounted host data/models wins. Both classifier backends (v2, the DINOv2
# default; fishial, the legacy bundle) are fetched, so reverting stays an env-var flip.

# ---- species ----------------------------------------------------------------
# The live picture labels boxes with common names (services/worker/app/box_label.py; 2026-12-03),
# most of which come from the community species sheet. Its manifest is git-ignored, so this stage
# builds it from the tracked assets/species.xlsx, as the dashboard image does, and both targets
# copy the one file beside common/ (services/common/common_names.py reads /app/assets).
FROM python:3.11-slim AS species
RUN pip install --no-cache-dir openpyxl==3.1.5
COPY scripts/build_species_manifest.py /build/scripts/build_species_manifest.py
COPY assets/species.xlsx /build/assets/species.xlsx
RUN python /build/scripts/build_species_manifest.py > /dev/null

# ---- cpu --------------------------------------------------------------------
FROM python:3.11-slim AS cpu
ARG GIT_SHA=unknown
ENV GIT_SHA=$GIT_SHA

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# ffmpeg (RTSP/H.264 decode) + libGL/glib (opencv-headless still wants them).
RUN apt-get update && apt-get install -y --no-install-recommends \
        libgl1 libglib2.0-0 ffmpeg ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY services/worker/requirements-cpu.txt services/worker/requirements.txt /app/
RUN pip install -r /app/requirements-cpu.txt && pip install -r /app/requirements.txt

COPY services/common /app/common
COPY --from=species /build/assets/species_manifest.json /app/assets/species_manifest.json
COPY scripts/fetch_models.py /app/fetch_models.py
COPY services/worker/entrypoint.sh /app/entrypoint.sh
COPY services/worker/app /app/app

ENV PYTHONPATH=/app \
    WORKER_HTTP_PORT=8081 \
    CLASSIFIER_BACKEND=v2 \
    DETECTOR_PATH=/data/models/detector_v26/model.pt \
    CLASSIFIER_PATH=/data/models/classifier_v0_10_2/model.pt \
    CLASSIFIER_INFERENCE_MODULE_DIR=/data/models/classifier_v0_10_2 \
    CLASSIFIER_V2_CHECKPOINT=/data/models/classifier_v2/checkpoint_best.pt \
    CLASSIFIER_V2_CLASSES_JSON=/data/models/classifier_v2/classes.json \
    EVENTS_LOG_DIR=/data/logs/events \
    FRAMES_URL=file:///data/frames \
    MODELS_URL=file:///data/models \
    MODELS_DIR=/data/models \
    DEVICE=cpu \
    CLASSIFIER_AUTOCAST=off \
    CLASSIFIER_V2_COMPILE=false

EXPOSE 8081
HEALTHCHECK --interval=15s --timeout=5s --start-period=120s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8081/healthz || exit 1
ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["python", "-m", "app.main"]

# ---- cuda (default target) --------------------------------------------------
FROM nvidia/cuda:12.4.1-runtime-ubuntu22.04 AS cuda
ARG GIT_SHA=unknown
ENV GIT_SHA=$GIT_SHA

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# python3.11 + ffmpeg (RTSP/H.264 decode) + libGL/glib (opencv-headless
# still pulls a few system libs even though it's GUI-less). We don't
# install `python3-pip` from apt — that binds pip to the distro's
# default Python (3.10 on Ubuntu 22.04), which would silently install
# cp310 wheels and miss recent releases that only ship cp311+ wheels
# (e.g., scipy 1.17.x). Ubuntu also disables ensurepip on the system
# Python, so we bootstrap pip via the official get-pip.py installer
# bound explicitly to the python3.11 interpreter.
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3.11 python3.11-venv \
        libgl1 libglib2.0-0 \
        ffmpeg \
        ca-certificates curl \
    && rm -rf /var/lib/apt/lists/* \
    && ln -sf /usr/bin/python3.11 /usr/local/bin/python \
    && ln -sf /usr/bin/python3.11 /usr/local/bin/python3 \
    && curl -sSL https://bootstrap.pypa.io/get-pip.py | python3.11 \
    && python3.11 -m pip install --no-cache-dir --upgrade pip

WORKDIR /app

# Always invoke pip via `python -m pip` so it uses our 3.11 interpreter
# (and finds cp311 wheels). requirements-cuda.txt declares its own
# --extra-index-url for the CUDA 12.4 torch wheels.
COPY services/worker/requirements-cuda.txt services/worker/requirements.txt /app/
RUN python -m pip install --no-cache-dir -r /app/requirements-cuda.txt -r /app/requirements.txt

# Application code last so dev rebuilds skip the slow layers above.
COPY services/common /app/common
COPY --from=species /build/assets/species_manifest.json /app/assets/species_manifest.json
COPY scripts/fetch_models.py /app/fetch_models.py
COPY services/worker/entrypoint.sh /app/entrypoint.sh
COPY services/worker/app /app/app

# Sensible runtime defaults; everything is overridable via env or .env.
# CLASSIFIER_BACKEND=v2 is the new default; set to "fishial" to roll back.
ENV PYTHONPATH=/app \
    WORKER_HTTP_PORT=8081 \
    CLASSIFIER_BACKEND=v2 \
    DETECTOR_PATH=/data/models/detector_v26/model.pt \
    CLASSIFIER_PATH=/data/models/classifier_v0_10_2/model.pt \
    CLASSIFIER_INFERENCE_MODULE_DIR=/data/models/classifier_v0_10_2 \
    CLASSIFIER_V2_CHECKPOINT=/data/models/classifier_v2/checkpoint_best.pt \
    CLASSIFIER_V2_CLASSES_JSON=/data/models/classifier_v2/classes.json \
    EVENTS_LOG_DIR=/data/logs/events \
    FRAMES_URL=file:///data/frames \
    MODELS_URL=file:///data/models \
    MODELS_DIR=/data/models

EXPOSE 8081

# Long start-period: cold start downloads + JIT-compiles ~10 s of CUDA
# kernels before /healthz responds.
HEALTHCHECK --interval=15s --timeout=5s --start-period=120s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8081/healthz || exit 1

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["python", "-m", "app.main"]

# ---- trainer ----------------------------------------------------------------
# The training machine's image (spec docs/superpowers/specs/2026-11-23-training-machine-design.md):
# the CUDA stage above plus scikit-learn (the DGX training environment's version) and the training
# scripts, laid out so /app is the repository root the scripts expect (data/ under it). A SageMaker
# training job runs it as `<entrypoint> train`; scripts/train_job.py ignores the "train". CI builds it
# right after the worker image and pushes it to its own repository, ai-wahoobay-trainer.
FROM cuda AS trainer
RUN python -m pip install --no-cache-dir scikit-learn==1.8.0
COPY assets/taxonomy.csv /app/assets/taxonomy.csv
COPY scripts/finetune_init.py scripts/assemble_training_set.py scripts/train_baseline.py scripts/train_job.py /app/scripts/
HEALTHCHECK NONE
ENTRYPOINT ["python", "/app/scripts/train_job.py"]
CMD []
