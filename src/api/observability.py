"""Метрики Prometheus и JSON-логи API."""

import json
import logging
import logging.config
import time
import traceback
from datetime import datetime, timezone

from prometheus_client import Counter, Gauge, Histogram, start_http_server

REQUESTS = Counter(
    "http_requests_total", "HTTP-запросы к API", ["method", "route", "status"]
)
LATENCY = Histogram(
    "http_request_duration_seconds",
    "Время обработки запроса",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
)
IN_PROGRESS = Gauge("http_requests_in_progress", "Запросы в обработке")
INFERENCE = Histogram(
    "model_inference_duration_seconds",
    "Время инференса onnxruntime на один вызов",
    buckets=(0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25),
)
BATCH = Histogram(
    "model_batch_size",
    "Клиентов в одном запросе",
    buckets=(1, 10, 50, 100, 250, 500, 1000),
)
PREDICTIONS = Counter(
    "model_predictions_total",
    "Предсказания модели по классам",
    ["model_version", "prediction"],
)
PROBABILITY = Histogram(
    "model_default_probability",
    "Распределение вероятности дефолта",
    ["model_version"],
    buckets=tuple(round(0.05 * i, 2) for i in range(1, 21)),
)
AUTH_FAILURES = Counter("api_auth_failures_total", "Запросы с неверным X-API-Key")
MODEL_INFO = Gauge(
    "model_info",
    "Загруженная модель, значение всегда 1",
    ["model_name", "model_version", "revision", "model_md5"],
)

# пробы Kubernetes идут каждые несколько секунд, в логах они только шум
QUIET_ROUTES = {"/health", "/ready"}

log = logging.getLogger("api")


class JsonFormatter(logging.Formatter):
    """Одна строка JSON на запись; severity читают Cloud Logging и Loki."""

    def format(self, record):
        entry = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(
                timespec="milliseconds"
            ),
            "severity": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        entry.update(getattr(record, "fields", {}))
        if record.exc_info:
            entry["traceback"] = "".join(traceback.format_exception(*record.exc_info))
        return json.dumps(entry, ensure_ascii=False)


# всё в stdout одной строкой JSON: текст в stderr GKE помечает как ERROR
LOG_CONFIG = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"json": {"()": JsonFormatter}},
    "handlers": {
        "stdout": {
            "class": "logging.StreamHandler",
            "formatter": "json",
            "stream": "ext://sys.stdout",
        }
    },
    "loggers": {
        "uvicorn": {"handlers": ["stdout"], "level": "INFO", "propagate": False},
        "api": {"handlers": ["stdout"], "level": "INFO", "propagate": False},
        # запросы логирует observe_request, access-лог uvicorn их бы дублировал
        "uvicorn.access": {"handlers": [], "level": "WARNING", "propagate": False},
    },
    "root": {"handlers": ["stdout"], "level": "WARNING"},
}


def setup_logging():
    """JSON-логи для API, uvicorn и предупреждений Python."""
    logging.config.dictConfig(LOG_CONFIG)
    logging.captureWarnings(True)


def init_series(model_version):
    """Серии с нулями до первого запроса, иначе rate() не видит первый всплеск."""
    for route in ("/predict", "/predict_batch"):
        LATENCY.labels("POST", route)
        REQUESTS.labels("POST", route, "200")
    for cls in ("0", "1"):
        PREDICTIONS.labels(model_version, cls)
    PROBABILITY.labels(model_version)


def start_metrics_server(port):
    """Метрики на отдельном порту: через Gateway их снаружи не достать."""
    if port > 0:
        start_http_server(port)


def route_of(request):
    # шаблон пути, а не сам путь, чтобы не плодить серии
    route = request.scope.get("route")
    return getattr(route, "path", "unmatched")


async def observe_request(request, call_next):
    """Middleware: метрики и строка лога на каждый запрос."""
    start = time.perf_counter()
    IN_PROGRESS.inc()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    except Exception:
        log.exception(
            "необработанная ошибка",
            extra={"fields": {"path": request.url.path, "method": request.method}},
        )
        raise
    finally:
        IN_PROGRESS.dec()
        elapsed = time.perf_counter() - start
        route = route_of(request)
        REQUESTS.labels(request.method, route, str(status)).inc()
        LATENCY.labels(request.method, route).observe(elapsed)
        if route not in QUIET_ROUTES:
            level = logging.ERROR if status >= 500 else logging.INFO
            if status in (401, 413, 422):
                level = logging.WARNING
            log.log(
                level,
                "request",
                extra={
                    "fields": {
                        "method": request.method,
                        "route": route,
                        "status": status,
                        "duration_ms": round(elapsed * 1000, 2),
                        "batch_size": getattr(request.state, "batch_size", None),
                        "model_version": getattr(request.state, "model_version", None),
                        "default_probability": getattr(
                            request.state, "probability", None
                        ),
                        "client_id": request.headers.get("x-client-id", "")[:64]
                        or None,
                    }
                },
            )
