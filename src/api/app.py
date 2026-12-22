"""REST API для PD-модели. Инференс через onnxruntime, предобработка внутри графа."""

import hashlib
import json
import os
import secrets
import time
from contextlib import asynccontextmanager

import numpy as np
import onnxruntime as ort
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from src.api import observability as obs
from src.data.columns import FEATURE_COLS

state = {}


def file_md5(path):
    """md5 файла модели: тот же хеш, что у DVC в dvc.lock."""
    with open(path, "rb") as f:
        return hashlib.md5(f.read(), usedforsecurity=False).hexdigest()


def load_session(model_path, threads):
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = threads
    opts.inter_op_num_threads = 1
    return ort.InferenceSession(model_path, opts, providers=["CPUExecutionProvider"])


@asynccontextmanager
async def lifespan(app):
    # пути и версия зашиты в образ (ENV в Dockerfile), порог и потоки - из ConfigMap
    model_path = os.getenv("MODEL_PATH", "models/nn/pipeline.onnx")
    with open(os.getenv("META_PATH", "models/nn/meta.json")) as f:
        meta = json.load(f)
    session = load_session(model_path, int(os.getenv("ORT_THREADS", "1")))

    state["session"] = session
    state["input_name"] = session.get_inputs()[0].name
    state["threshold"] = float(os.getenv("THRESHOLD", meta["threshold"]))
    state["model_name"] = meta["model_name"]
    state["model_version"] = os.getenv("MODEL_VERSION", meta["model_name"])
    state["model_md5"] = file_md5(model_path)
    state["api_key"] = os.getenv("API_KEY", "")
    state["revision"] = os.getenv("APP_REVISION", "unknown")

    obs.setup_logging()
    obs.MODEL_INFO.clear()
    obs.MODEL_INFO.labels(
        state["model_name"],
        state["model_version"],
        state["revision"],
        state["model_md5"],
    ).set(1)
    obs.init_series(state["model_version"])
    obs.start_metrics_server(int(os.getenv("METRICS_PORT", "0")))
    obs.log.info(
        "модель загружена",
        extra={
            "fields": {
                "model_version": state["model_version"],
                "revision": state["revision"],
            }
        },
    )
    yield
    state.clear()


# префикс /api для Swagger (root_path) передаёт uvicorn, см. src/api/serve.py
app = FastAPI(
    title="Credit Default Prediction API",
    version="2.0.0",
    lifespan=lifespan,
)
app.middleware("http")(obs.observe_request)


class ClientData(BaseModel):
    """Данные клиента, ограничения те же, что в правилах Great Expectations."""

    LIMIT_BAL: float = Field(gt=0, le=2_000_000)
    SEX: int = Field(ge=1, le=2)
    EDUCATION: int = Field(ge=0, le=6)
    MARRIAGE: int = Field(ge=0, le=3)
    AGE: int = Field(ge=18, le=100)
    PAY_0: int = Field(ge=-2, le=9)
    PAY_2: int = Field(ge=-2, le=9)
    PAY_3: int = Field(ge=-2, le=9)
    PAY_4: int = Field(ge=-2, le=9)
    PAY_5: int = Field(ge=-2, le=9)
    PAY_6: int = Field(ge=-2, le=9)
    BILL_AMT1: float = Field(ge=-1_000_000, le=3_000_000)
    BILL_AMT2: float = Field(ge=-1_000_000, le=3_000_000)
    BILL_AMT3: float = Field(ge=-1_000_000, le=3_000_000)
    BILL_AMT4: float = Field(ge=-1_000_000, le=3_000_000)
    BILL_AMT5: float = Field(ge=-1_000_000, le=3_000_000)
    BILL_AMT6: float = Field(ge=-1_000_000, le=3_000_000)
    PAY_AMT1: float = Field(ge=0, le=3_000_000)
    PAY_AMT2: float = Field(ge=0, le=3_000_000)
    PAY_AMT3: float = Field(ge=0, le=3_000_000)
    PAY_AMT4: float = Field(ge=0, le=3_000_000)
    PAY_AMT5: float = Field(ge=0, le=3_000_000)
    PAY_AMT6: float = Field(ge=0, le=3_000_000)

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "LIMIT_BAL": 20000,
                "SEX": 2,
                "EDUCATION": 2,
                "MARRIAGE": 1,
                "AGE": 24,
                "PAY_0": 2,
                "PAY_2": 2,
                "PAY_3": -1,
                "PAY_4": -1,
                "PAY_5": -2,
                "PAY_6": -2,
                "BILL_AMT1": 3913,
                "BILL_AMT2": 3102,
                "BILL_AMT3": 689,
                "BILL_AMT4": 0,
                "BILL_AMT5": 0,
                "BILL_AMT6": 0,
                "PAY_AMT1": 0,
                "PAY_AMT2": 689,
                "PAY_AMT3": 0,
                "PAY_AMT4": 0,
                "PAY_AMT5": 0,
                "PAY_AMT6": 0,
            }
        },
    )


class Prediction(BaseModel):
    default_prediction: int
    default_probability: float
    model_version: str

    model_config = ConfigDict(protected_namespaces=())


def check_api_key(x_api_key: str = Header(default="")):
    """Ключ из Secret; если API_KEY не задан (локально, тесты), проверки нет."""
    expected = state.get("api_key", "")
    if expected and not secrets.compare_digest(x_api_key, expected):
        obs.AUTH_FAILURES.inc()
        raise HTTPException(status_code=401, detail="Неверный X-API-Key")


def run_model(clients, request):
    # порядок колонок как при обучении, без pandas
    X = np.array(
        [[getattr(c, col) for col in FEATURE_COLS] for c in clients], dtype=np.float32
    )
    start = time.perf_counter()
    proba = state["session"].run(None, {state["input_name"]: X})[0]
    obs.INFERENCE.observe(time.perf_counter() - start)

    version = state["model_version"]
    request.state.batch_size = len(clients)
    request.state.model_version = version
    # для shadow и A/B: по client_id сопоставляю ответы двух версий в логах
    if len(clients) == 1:
        request.state.probability = round(float(proba[0]), 6)
    obs.BATCH.observe(len(clients))
    labels = (proba >= state["threshold"]).astype(int)
    for cls in (0, 1):
        n = int((labels == cls).sum())
        if n:
            obs.PREDICTIONS.labels(version, str(cls)).inc(n)
    for p in proba:
        obs.PROBABILITY.labels(version).observe(float(p))
    return [
        Prediction(
            default_prediction=int(p >= state["threshold"]),
            default_probability=float(p),
            model_version=version,
        )
        for p in proba
    ]


@app.get("/")
def root():
    return {"message": "Credit Default Prediction API is alive!"}


@app.get("/health")
def health():
    """Liveness: процесс жив."""
    return {"status": "ok"}


@app.get("/ready")
def ready():
    """Readiness: модель загружена и отвечает."""
    if "session" not in state:
        raise HTTPException(status_code=503, detail="Модель не загружена")
    return {
        "status": "ready",
        "model_name": state["model_name"],
        "model_version": state["model_version"],
        "model_md5": state["model_md5"],
        "threshold": state["threshold"],
        "revision": state["revision"],
    }


@app.post("/predict", response_model=Prediction, dependencies=[Depends(check_api_key)])
def predict_one(client: ClientData, request: Request):
    return run_model([client], request)[0]


@app.post(
    "/predict_batch",
    response_model=list[Prediction],
    dependencies=[Depends(check_api_key)],
)
def predict_batch(clients: list[ClientData], request: Request):
    if not clients:
        raise HTTPException(status_code=422, detail="Пустой список клиентов")
    if len(clients) > 1000:
        raise HTTPException(status_code=413, detail="Не больше 1000 клиентов за запрос")
    return run_model(clients, request)
