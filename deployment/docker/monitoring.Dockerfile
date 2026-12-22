# syntax=docker/dockerfile:1
# Отчёты дрифта Evidently и Evidently UI. Данные, модель и workspace монтируются томами
# (docker-compose.yml, профиль monitoring), в образе только код и зависимости.

FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY requirements-monitoring.txt .
RUN grep -v '^pytest' requirements-monitoring.txt > /tmp/req.txt && \
    pip install -r /tmp/req.txt && pip uninstall -y pip

FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS runtime
# DO_NOT_TRACK отключает телеметрию Evidently
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH \
    DO_NOT_TRACK=1 \
    HOME=/tmp
WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY src/__init__.py src/__init__.py
COPY src/data/__init__.py src/data/columns.py src/data/
COPY src/monitoring/ src/monitoring/

ARG GIT_SHA=unknown
LABEL org.opencontainers.image.title="credit-scoring-monitoring" \
      org.opencontainers.image.revision=$GIT_SHA

RUN /usr/local/bin/python -m pip uninstall -y pip && \
    useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app
USER 10001

EXPOSE 8001
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8001/api/version')"

CMD ["evidently", "ui", "--workspace", "/app/reports/evidently", "--host", "0.0.0.0", "--port", "8001"]
