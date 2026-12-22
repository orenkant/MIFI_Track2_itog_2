import json
import logging

import pandas as pd
import pytest
import torch
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from src.api.app import ClientData, app
from src.api.observability import JsonFormatter
from src.data.columns import FEATURE_COLS
from src.data.make_dataset import clean_data
from src.models.nn import CreditMLP, create_nn_preprocessor
from src.models.onnx_conversion import PipelineModel, export_onnx
from tests.conftest import SAMPLE_PATH

EXAMPLE = ClientData.model_config["json_schema_extra"]["example"]
THRESHOLD = 0.3


@pytest.fixture(scope="module")
def model_files(tmp_path_factory):
    # настоящая модель лежит в DVC, для тестов собираю pipeline.onnx на выборке
    df = clean_data(pd.read_csv(SAMPLE_PATH))
    pre = create_nn_preprocessor().fit(df[FEATURE_COLS])
    n_features = pre.transform(df[FEATURE_COLS].head(1)).shape[1]
    torch.manual_seed(0)
    model = CreditMLP(n_features, hidden=(8,))

    tmp = tmp_path_factory.mktemp("model")
    model_path, meta_path = tmp / "pipeline.onnx", tmp / "meta.json"
    export_onnx(PipelineModel(pre, model), len(FEATURE_COLS), model_path)
    meta_path.write_text(json.dumps({"model_name": "test", "threshold": THRESHOLD}))
    return model_path, meta_path


@pytest.fixture
def client(model_files, monkeypatch):
    model_path, meta_path = model_files
    monkeypatch.setenv("MODEL_PATH", str(model_path))
    monkeypatch.setenv("META_PATH", str(meta_path))
    monkeypatch.setenv("MODEL_VERSION", "test-v1")
    monkeypatch.setenv("APP_REVISION", "abc123")
    with TestClient(app) as c:
        yield c


def test_root(client):
    assert client.get("/").status_code == 200


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_ready(client):
    body = client.get("/ready").json()
    assert body["status"] == "ready"
    assert body["threshold"] == THRESHOLD
    assert body["model_version"] == "test-v1"
    assert len(body["model_md5"]) == 32
    assert body["revision"] == "abc123"


def test_predict(client):
    resp = client.post("/predict", json=EXAMPLE)
    assert resp.status_code == 200
    body = resp.json()
    assert 0 <= body["default_probability"] <= 1
    # класс должен соответствовать порогу из meta
    assert body["default_prediction"] == int(body["default_probability"] >= THRESHOLD)
    assert body["model_version"] == "test-v1"


def test_predict_batch(client, raw_sample):
    rows = raw_sample[FEATURE_COLS].head(5).to_dict(orient="records")
    resp = client.post("/predict_batch", json=rows)
    assert resp.status_code == 200
    assert len(resp.json()) == 5


@pytest.mark.parametrize(
    "field, value", [("AGE", 10), ("SEX", 3), ("PAY_0", 15), ("LIMIT_BAL", -100)]
)
def test_predict_rejects_invalid_values(client, field, value):
    resp = client.post("/predict", json={**EXAMPLE, field: value})
    assert resp.status_code == 422


def test_predict_rejects_missing_field(client):
    data = {k: v for k, v in EXAMPLE.items() if k != "PAY_0"}
    assert client.post("/predict", json=data).status_code == 422


def test_predict_rejects_extra_field(client):
    assert client.post("/predict", json={**EXAMPLE, "ID": 1}).status_code == 422


def test_predict_batch_matches_single(client):
    single = client.post("/predict", json=EXAMPLE).json()
    batch = client.post("/predict_batch", json=[EXAMPLE, EXAMPLE]).json()
    assert batch[0]["default_probability"] == pytest.approx(
        single["default_probability"]
    )


def test_predict_batch_rejects_too_many(client):
    assert client.post("/predict_batch", json=[EXAMPLE] * 1001).status_code == 413


def test_predict_batch_rejects_empty_list(client):
    assert client.post("/predict_batch", json=[]).status_code == 422


def test_api_key_required_when_set(model_files, monkeypatch):
    model_path, meta_path = model_files
    monkeypatch.setenv("MODEL_PATH", str(model_path))
    monkeypatch.setenv("META_PATH", str(meta_path))
    monkeypatch.setenv("API_KEY", "secret-key")
    with TestClient(app) as c:
        assert c.post("/predict", json=EXAMPLE).status_code == 401
        bad = {"X-API-Key": "wrong"}
        assert c.post("/predict", json=EXAMPLE, headers=bad).status_code == 401
        ok = {"X-API-Key": "secret-key"}
        assert c.post("/predict", json=EXAMPLE, headers=ok).status_code == 200
        # пробы Kubernetes ключ не требуют
        assert c.get("/ready").status_code == 200


def test_docs_behind_api_prefix(model_files, monkeypatch):
    # за Gateway префикс /api срезается, а Swagger должен ссылаться на /api/openapi.json
    model_path, meta_path = model_files
    monkeypatch.setenv("MODEL_PATH", str(model_path))
    monkeypatch.setenv("META_PATH", str(meta_path))
    with TestClient(app, root_path="/api") as c:
        assert "/api/openapi.json" in c.get("/docs").text
        assert c.get("/openapi.json").status_code == 200


def metric(name, **labels):
    """Значение метрики из реестра по умолчанию (0, если серии нет)."""
    return REGISTRY.get_sample_value(name, labels) or 0


def test_metrics_after_requests(client):
    before = metric(
        "http_requests_total", method="POST", route="/predict", status="200"
    )
    client.post("/predict", json=EXAMPLE)
    client.post("/predict_batch", json=[EXAMPLE] * 3)
    after = metric("http_requests_total", method="POST", route="/predict", status="200")
    assert after == before + 1
    assert metric("model_batch_size_count") >= 2
    assert metric("model_default_probability_count", model_version="test-v1") >= 4
    predicted = sum(
        metric("model_predictions_total", model_version="test-v1", prediction=p)
        for p in ("0", "1")
    )
    assert predicted >= 4
    info = metric(
        "model_info",
        model_name="test",
        model_version="test-v1",
        revision="abc123",
        model_md5=client.get("/ready").json()["model_md5"],
    )
    assert info == 1


def test_metrics_route_is_template(client):
    # несуществующий путь не создаёт свою серию
    client.get("/no-such-path")
    assert metric("http_requests_total", method="GET", route="unmatched", status="404")


def test_auth_failures_counted(model_files, monkeypatch):
    model_path, meta_path = model_files
    monkeypatch.setenv("MODEL_PATH", str(model_path))
    monkeypatch.setenv("META_PATH", str(meta_path))
    monkeypatch.setenv("API_KEY", "secret-key")
    before = metric("api_auth_failures_total")
    with TestClient(app) as c:
        c.post("/predict", json=EXAMPLE, headers={"X-API-Key": "wrong"})
    assert metric("api_auth_failures_total") == before + 1


def test_json_log_format():
    record = logging.LogRecord("api", logging.ERROR, "", 0, "request", None, None)
    record.fields = {"route": "/predict", "status": 500}
    entry = json.loads(JsonFormatter().format(record))
    assert entry["severity"] == "ERROR"
    assert entry["time"].endswith("+00:00")
    assert entry["route"] == "/predict" and entry["status"] == 500


def test_request_log_has_client_and_probability(client, caplog):
    with caplog.at_level(logging.INFO, logger="api"):
        body = client.post(
            "/predict", json=EXAMPLE, headers={"x-client-id": "c1"}
        ).json()
    fields = [getattr(r, "fields", {}) for r in caplog.records]
    entry = next(x for x in fields if x.get("route") == "/predict")
    assert entry["client_id"] == "c1"
    assert entry["default_probability"] == pytest.approx(
        body["default_probability"], abs=1e-6
    )
    assert entry["model_version"] == "test-v1"


def test_series_exist_before_first_request(client):
    labels = {"method": "POST", "route": "/predict_batch"}
    assert (
        REGISTRY.get_sample_value("http_request_duration_seconds_count", labels)
        is not None
    )
