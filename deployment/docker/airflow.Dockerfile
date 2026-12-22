# syntax=docker/dockerfile:1
# checkov:skip=CKV_DOCKER_2:образ общий для нескольких сервисов, healthcheck у каждого свой в compose
# Airflow для DAG переобучения (airflow/docker-compose.yml).
# Задачи запускаются в отдельных venv, а не в окружении Airflow: у обучения свои версии
# torch, mlflow и great_expectations, у отчётов дрифта pandas 2 (Evidently 0.7 не работает
# с pandas 3). Так зависимости Airflow и проекта не мешают друг другу.

FROM apache/airflow:slim-3.4.1-python3.14@sha256:bdc8874486b6ebae6c94880511050f095101c0bc9d726796d2b1bd43666b48a0

USER root
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY requirements.txt requirements-api.txt requirements-monitoring.txt /tmp/req/
RUN python -m venv /opt/venvs/train && \
    /opt/venvs/train/bin/pip install -r /tmp/req/requirements.txt && \
    python -m venv /opt/venvs/monitoring && \
    grep -v '^pytest' /tmp/req/requirements-monitoring.txt > /tmp/req/monitoring.txt && \
    /opt/venvs/monitoring/bin/pip install -r /tmp/req/monitoring.txt && \
    rm -rf /tmp/req

USER airflow
# драйвер Postgres для базы метаданных, версии по constraints самого Airflow
RUN pip install "apache-airflow==3.4.1" "apache-airflow-providers-postgres==7.1.2" \
    --constraint https://raw.githubusercontent.com/apache/airflow/constraints-3.4.1/constraints-3.14.txt

# код задач; данные, модель из DVC и рабочий каталог монтируются томами
WORKDIR /opt/airflow/project
COPY --chown=airflow:root src/ src/
COPY --chown=airflow:root params.yaml metrics_nn.json ./
COPY --chown=airflow:root airflow/dags/ /opt/airflow/dags/

ARG GIT_SHA=unknown
LABEL org.opencontainers.image.title="credit-scoring-airflow" \
      org.opencontainers.image.revision=$GIT_SHA
WORKDIR /opt/airflow
