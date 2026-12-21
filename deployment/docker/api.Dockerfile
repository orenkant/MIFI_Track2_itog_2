# syntax=docker/dockerfile:1
# checkov:skip=CKV_DOCKER_7:model-${MODEL_SOURCE} - стадия этого файла, не внешний образ

# откуда брать модель: dvc - из remote в GCS (нужен ключ GCP),
# local - из контекста сборки после dvc repro на данных с Kaggle
ARG MODEL_SOURCE=dvc

# 1. зависимости в отдельном venv, в итоговый образ копируется только он
FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY requirements-api.txt .
# pip в рантайме не нужен, убираю его из venv
RUN pip install -r requirements-api.txt && pip uninstall -y pip

# 2a. модель из DVC (remote в GCS). Ключ передаётся как build secret
# и в слои образа не попадает
FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS model-dvc
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN pip install dvc==3.67.1 dvc-gs==3.1.0
WORKDIR /src
COPY .dvc/config .dvc/config
COPY dvc.yaml dvc.lock ./
ARG MODEL_FILE=models/nn/pipeline.onnx
RUN --mount=type=secret,id=gcp_credentials,target=/run/secrets/gcp.json \
    dvc config --local core.no_scm true && \
    GOOGLE_APPLICATION_CREDENTIALS=/run/secrets/gcp.json dvc pull "$MODEL_FILE"

# 2b. модель из контекста, без доступа к GCP
FROM scratch AS model-local
ARG MODEL_FILE=models/nn/pipeline.onnx
COPY ${MODEL_FILE} /src/${MODEL_FILE}

# BuildKit собирает только выбранную стадию, вторая пропускается
FROM model-${MODEL_SOURCE} AS model

# 3. итоговый образ: venv, код API и модель
FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH \
    MODEL_PATH=/app/models/nn/pipeline.onnx \
    META_PATH=/app/models/nn/meta.json \
    METRICS_PORT=9000 \
    HOME=/tmp
WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY src/__init__.py src/__init__.py
COPY src/data/__init__.py src/data/columns.py src/data/
COPY src/api/ src/api/
COPY models/nn/meta.json models/nn/meta.json
ARG MODEL_FILE=models/nn/pipeline.onnx
COPY --from=model /src/${MODEL_FILE} models/nn/pipeline.onnx

ARG MODEL_VERSION=mlp-v1
ARG GIT_SHA=unknown
# по revision в /ready CI видит, на какую версию попал запрос
ENV MODEL_VERSION=$MODEL_VERSION APP_REVISION=$GIT_SHA
LABEL org.opencontainers.image.title="credit-scoring-api" \
      org.opencontainers.image.revision=$GIT_SHA \
      model.version=$MODEL_VERSION

# HOME=/tmp: корень только для чтения, а onnxruntime при импорте пишет id телеметрии
# в домашний каталог и иначе ругается в stderr.
# Системный pip из базового образа тоже убираю: он не нужен, а сканер находит в нём CVE.
# Числовой uid, чтобы в Kubernetes работал runAsNonRoot
RUN /usr/local/bin/python -m pip uninstall -y pip && \
    useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app
USER 10001

# 8000 - API, 9000 - метрики Prometheus
EXPOSE 8000 9000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"

CMD ["python", "-m", "src.api.serve"]
