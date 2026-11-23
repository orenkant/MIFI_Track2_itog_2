# syntax=docker/dockerfile:1

# 1. зависимости в отдельном venv, в итоговый образ копируется только он
FROM python:3.14-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY requirements-api.txt .
# pip в рантайме не нужен, убираю его из venv
RUN pip install -r requirements-api.txt && pip uninstall -y pip

# 2. модель из DVC (remote в GCS). Ключ передаётся как build secret
# и в слои образа не попадает
FROM python:3.14-slim AS dvc
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN pip install dvc==3.67.1 dvc-gs==3.1.0
WORKDIR /src
COPY .dvc/config .dvc/config
COPY dvc.yaml dvc.lock ./
ARG MODEL_FILE=models/nn/pipeline.onnx
RUN --mount=type=secret,id=gcp_credentials,target=/run/secrets/gcp.json \
    dvc config --local core.no_scm true && \
    GOOGLE_APPLICATION_CREDENTIALS=/run/secrets/gcp.json dvc pull "$MODEL_FILE"

# 3. итоговый образ: venv, код API и модель
FROM python:3.14-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH \
    MODEL_PATH=/app/models/nn/pipeline.onnx \
    META_PATH=/app/models/nn/meta.json
WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY src/__init__.py src/__init__.py
COPY src/data/__init__.py src/data/columns.py src/data/
COPY src/api/ src/api/
COPY models/nn/meta.json models/nn/meta.json
ARG MODEL_FILE=models/nn/pipeline.onnx
COPY --from=dvc /src/${MODEL_FILE} models/nn/pipeline.onnx

ARG MODEL_VERSION=mlp-v1
ARG GIT_SHA=unknown
ENV MODEL_VERSION=$MODEL_VERSION
LABEL org.opencontainers.image.title="credit-scoring-api" \
      org.opencontainers.image.revision=$GIT_SHA \
      model.version=$MODEL_VERSION

# числовой uid, чтобы в Kubernetes работал runAsNonRoot
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app
USER 10001

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"

CMD ["uvicorn", "src.api.app:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
