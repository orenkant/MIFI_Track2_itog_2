# syntax=docker/dockerfile:1
# checkov:skip=CKV_DOCKER_2:разовый Job бенчмарка, HEALTHCHECK не нужен
# checkov:skip=CKV_DOCKER_7:deps-${VARIANT} и data-${DATA_SOURCE} - стадии этого файла, не внешние образы
# Образ для бенчмарка инференса на инстансах GKE (этап 1).
# VARIANT=cpu - узлы e2/n2 и kind, VARIANT=gpu - узел с T4 (CUDA 13).
ARG VARIANT=cpu
ARG DATA_SOURCE=dvc

FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS deps-cpu
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY deployment/docker/requirements-benchmark.txt .
RUN pip install torch==2.15.0+cpu --index-url https://download.pytorch.org/whl/cpu && \
    pip install onnxruntime==1.32.0 -r requirements-benchmark.txt && \
    pip uninstall -y pip

# onnxruntime-gpu 1.32 собран под CUDA 13, torch под CUDA 13 есть только 2.14.1;
# CUDA и cuDNN ставятся pip-пакетами nvidia-*, драйвер монтирует GKE
FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS deps-gpu
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY deployment/docker/requirements-benchmark.txt .
RUN pip install torch==2.14.1+cu130 --index-url https://download.pytorch.org/whl/cu130 && \
    pip install "onnxruntime-gpu[cuda,cudnn]==1.32.0" -r requirements-benchmark.txt && \
    pip uninstall -y pip

FROM deps-${VARIANT} AS deps

# модели, препроцессор, HistGB и тестовая выборка
FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS data-dvc
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN pip install dvc==3.67.1 dvc-gs==3.1.0
WORKDIR /src
COPY .dvc/config .dvc/config
COPY dvc.yaml dvc.lock ./
RUN --mount=type=secret,id=gcp_credentials,target=/run/secrets/gcp.json \
    dvc config --local core.no_scm true && \
    GOOGLE_APPLICATION_CREDENTIALS=/run/secrets/gcp.json dvc pull \
      models/model.pkl models/nn/preprocessor.pkl models/nn/mlp.pt \
      models/nn/model.onnx models/nn/model_int8.onnx \
      models/nn/pipeline.onnx models/nn/pipeline_int8.onnx data/processed/test.csv

FROM scratch AS data-local
COPY models/ /src/models/
COPY data/processed/test.csv /src/data/processed/test.csv

FROM data-${DATA_SOURCE} AS data

FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:/usr/local/nvidia/bin:$PATH \
    LD_LIBRARY_PATH=/usr/local/nvidia/lib64
WORKDIR /app
COPY --from=deps /opt/venv /opt/venv
COPY src/__init__.py src/__init__.py
COPY src/data/__init__.py src/data/columns.py src/data/
COPY src/features/ src/features/
COPY src/models/__init__.py src/models/nn.py src/models/metrics.py src/models/benchmark.py src/models/
COPY src/models/pipeline.py src/models/
COPY models/nn/meta.json models/nn/meta.json
COPY --from=data /src/models/ models/
COPY --from=data /src/data/ data/

# системный pip из базового образа в рантайме не нужен
RUN /usr/local/bin/python -m pip uninstall -y pip && \
    useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app
USER 10001
ENTRYPOINT ["python", "-m", "src.models.benchmark"]
CMD ["--out-dir", "/tmp", "--print-csv", "--record-hardware"]
