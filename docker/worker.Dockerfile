# Orquestarr worker: procesamiento de audio e IA en CPU (sin GPU).
# Python 3.12 + torch 2.8.0+cpu + faster-whisper 1.2.1 + demucs 4.1.0 + whisperx 3.8.6 (solo alineamiento).
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/tmp \
    ORQ_MUSIC_ROOT=/music \
    ORQ_DATA_ROOT=/data \
    HF_HOME=/data/models/hf \
    TORCH_HOME=/data/models/torch \
    NLTK_DATA=/data/models/nltk \
    XDG_CACHE_HOME=/data/models/cache \
    HF_HUB_DISABLE_TELEMETRY=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg tini \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY worker/requirements.lock /app/requirements.lock
# whisperx se instala sin dependencias: solo se usa su módulo de alineamiento
# (torch/torchaudio/transformers/nltk/pandas), evitando pyannote/lightning (~1 GB).
RUN pip install -r requirements.lock \
    && pip install --no-deps whisperx==3.8.6 \
    && python -c "import torch, torchaudio, faster_whisper, demucs.apply, whisperx.alignment; print('torch', torch.__version__)"

COPY worker/orq_worker /app/orq_worker
COPY worker/tests /app/tests

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "orq_worker.main"]
HEALTHCHECK --interval=60s --timeout=10s --start-period=120s --retries=3 \
    CMD python -c "import os,sys,time; p='/tmp/orq-worker.alive'; sys.exit(0 if os.path.exists(p) and time.time()-os.path.getmtime(p)<180 else 1)"
