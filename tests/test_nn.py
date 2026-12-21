from pathlib import Path

import numpy as np
import onnxruntime as ort
import pandas as pd
import pytest
import torch

from src.data.columns import FEATURE_COLS, TARGET
from src.data.make_dataset import clean_data
from src.models.nn import (
    CreditMLP,
    ProbaModel,
    create_nn_preprocessor,
    predict_proba,
    to_matrix,
    train_mlp,
)
from src.models.onnx_conversion import PipelineModel, export_onnx, quantize

CFG = {
    "random_state": 0,
    "hidden": [16, 8],
    "dropout": 0.0,
    "lr": 0.01,
    "weight_decay": 0.0,
    "batch_size": 128,
    "max_epochs": 3,
    "patience": 2,
}


SAMPLE_PATH = Path(__file__).parent / "data" / "sample.csv"


@pytest.fixture(scope="module")
def fitted():
    # обучаю один раз на модуль, маленькая сеть на 1000 строк
    df = clean_data(pd.read_csv(SAMPLE_PATH))
    pre = create_nn_preprocessor().fit(df[FEATURE_COLS])
    X = to_matrix(pre, df)
    y = df[TARGET].to_numpy(np.float32)
    model, history = train_mlp(X, y, X, y, CFG)
    return df, pre, model, history


def run_onnx(path, X):
    sess = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    return sess.run(None, {"input": X})[0]


def test_training_returns_history(fitted):
    _, _, _, history = fitted
    assert {"epoch", "train_loss", "val_auc"} <= set(history.columns)
    assert 1 <= len(history) <= CFG["max_epochs"]


def test_predictions_are_probabilities(fitted):
    df, pre, model, _ = fitted
    proba = predict_proba(model, to_matrix(pre, df))
    assert proba.shape == (len(df),)
    assert ((proba >= 0) & (proba <= 1)).all()


def test_onnx_matches_pytorch(fitted, tmp_path):
    df, pre, model, _ = fitted
    X = to_matrix(pre, df)
    path = tmp_path / "model.onnx"
    export_onnx(ProbaModel(model), X.shape[1], path)
    assert np.abs(run_onnx(path, X) - predict_proba(model, X)).max() < 1e-5


def test_pipeline_onnx_matches_sklearn_preprocessing(fitted, tmp_path):
    df, pre, model, _ = fitted
    path = tmp_path / "pipeline.onnx"
    export_onnx(PipelineModel(pre, model), len(FEATURE_COLS), path)
    raw = df[FEATURE_COLS].to_numpy(np.float32)
    expected = predict_proba(model, to_matrix(pre, df))
    assert np.abs(run_onnx(path, raw) - expected).max() < 1e-5


def test_pipeline_layer_unknown_category_gives_zeros(fitted):
    df, pre, model, _ = fitted
    row = df[FEATURE_COLS].head(1).copy()
    row["EDUCATION"] = 99
    expected = to_matrix(pre, row)
    layer = PipelineModel(pre, model).pre
    got = layer(torch.from_numpy(row.to_numpy(np.float32))).numpy()
    assert np.abs(got - expected).max() < 1e-5


def test_int8_is_smaller_and_close(fitted, tmp_path):
    df, pre, _, _ = fitted
    X = to_matrix(pre, df)
    # размер как в params.yaml: у маленькой сети служебные узлы весят больше весов
    torch.manual_seed(0)
    model = CreditMLP(X.shape[1], hidden=(128, 64))
    fp32, int8 = tmp_path / "model.onnx", tmp_path / "model_int8.onnx"
    export_onnx(ProbaModel(model), X.shape[1], fp32)
    quantize(fp32, int8)
    assert int8.stat().st_size < fp32.stat().st_size
    assert np.abs(run_onnx(int8, X) - run_onnx(fp32, X)).max() < 0.05


def test_mlp_shape():
    model = CreditMLP(10, hidden=(4,), dropout=0.0)
    assert model(torch.zeros(3, 10)).shape == (3,)


def test_pipeline_layer_without_log_amounts(fitted):
    df, _, model, _ = fitted
    pre = create_nn_preprocessor(log_amounts=False).fit(df[FEATURE_COLS])
    layer = PipelineModel(pre, model).pre
    assert not layer.log_amounts
    got = layer(torch.from_numpy(df[FEATURE_COLS].to_numpy(np.float32))).numpy()
    assert np.abs(got - to_matrix(pre, df)).max() < 1e-4
