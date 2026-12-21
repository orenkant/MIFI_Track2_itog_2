# syntax=docker/dockerfile:1

FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY frontend/requirements.txt .
RUN pip install -r requirements.txt && pip uninstall -y pip

FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH \
    API_URL=http://credit-scoring-api:8000 \
    STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false
WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY frontend/app.py app.py

ARG GIT_SHA=unknown
LABEL org.opencontainers.image.title="credit-scoring-frontend" \
      org.opencontainers.image.revision=$GIT_SHA

# системный pip из базового образа в рантайме не нужен
RUN /usr/local/bin/python -m pip uninstall -y pip && \
    useradd --uid 10001 --create-home --shell /usr/sbin/nologin app
USER 10001

EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8501/_stcore/health')"

CMD ["streamlit", "run", "app.py", "--server.port=8501", "--server.address=0.0.0.0"]
