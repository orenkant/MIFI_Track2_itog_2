"""Проверка конвертации: сравниваю PyTorch, ONNX FP32 и ONNX INT8 на тесте."""

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import onnxruntime as ort
import pandas as pd

from src.data.columns import FEATURE_COLS, TARGET
from src.models.metrics import compute_metrics
from src.models.nn import NN_DIR, load_nn, predict_proba, to_matrix

# FP32 должен совпадать с PyTorch с точностью до ошибок округления,
# от INT8 жду небольшого расхождения, но без заметной потери качества
FP32_MAX_DIFF = 1e-5
INT8_MAX_DIFF = 0.05
INT8_MAX_AUC_DROP = 0.005


def onnx_proba(path, X):
    sess = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    return sess.run(None, {sess.get_inputs()[0].name: X})[0]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", default="data/processed/test.csv")
    parser.add_argument("--nn-dir", default=str(NN_DIR))
    parser.add_argument("--report", default="reports/onnx_validation.json")
    args = parser.parse_args()

    nn_dir = Path(args.nn_dir)
    preprocessor, model, meta = load_nn(nn_dir)
    df = pd.read_csv(args.data)
    X, y = to_matrix(preprocessor, df), df[TARGET].to_numpy()
    raw = df[FEATURE_COLS].to_numpy(np.float32)
    threshold = meta["threshold"]

    # pipeline_* получают сырые признаки, предобработка внутри графа
    proba = {
        "pytorch": predict_proba(model, X),
        "onnx_fp32": onnx_proba(nn_dir / "model.onnx", X),
        "onnx_int8": onnx_proba(nn_dir / "model_int8.onnx", X),
        "pipeline_fp32": onnx_proba(nn_dir / "pipeline.onnx", raw),
        "pipeline_int8": onnx_proba(nn_dir / "pipeline_int8.onnx", raw),
    }
    files = {
        "pytorch": "mlp.pt",
        "onnx_fp32": "model.onnx",
        "onnx_int8": "model_int8.onnx",
        "pipeline_fp32": "pipeline.onnx",
        "pipeline_int8": "pipeline_int8.onnx",
    }
    sizes = {k: (nn_dir / v).stat().st_size for k, v in files.items()}

    base = proba["pytorch"]
    base_cls = base >= threshold
    report = {"rows": len(X), "threshold": threshold, "models": {}}
    for name, p in proba.items():
        diff = np.abs(p - base)
        metrics = compute_metrics(y, p, threshold)
        report["models"][name] = {
            "size_kb": round(sizes[name] / 1024, 1),
            "max_abs_diff": float(diff.max()),
            "mean_abs_diff": float(diff.mean()),
            "same_class_share": float(np.mean((p >= threshold) == base_cls)),
            "roc_auc": round(metrics["roc_auc"], 4),
            "f1": round(metrics["f1"], 4),
        }

    models = report["models"]
    base_auc = models["pytorch"]["roc_auc"]
    checks = {}
    for prefix in ("onnx", "pipeline"):
        fp32, int8 = models[f"{prefix}_fp32"], models[f"{prefix}_int8"]
        checks[f"{prefix}_fp32_matches_pytorch"] = fp32["max_abs_diff"] < FP32_MAX_DIFF
        checks[f"{prefix}_int8_close"] = int8["max_abs_diff"] < INT8_MAX_DIFF
        checks[f"{prefix}_int8_auc_drop_ok"] = (
            base_auc - int8["roc_auc"] < INT8_MAX_AUC_DROP
        )
    report["checks"] = checks

    Path(args.report).parent.mkdir(parents=True, exist_ok=True)
    with open(args.report, "w") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)

    print(pd.DataFrame(report["models"]).T.to_string())
    for name, ok in checks.items():
        print(f"{'OK  ' if ok else 'FAIL'} {name}")
    if not all(checks.values()):
        sys.exit(1)


if __name__ == "__main__":
    main()
