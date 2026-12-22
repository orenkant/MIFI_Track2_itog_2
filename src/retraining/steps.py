"""Шаги DAG переобучения, каждый - отдельная команда.

  validate  - проверка батча недели (Great Expectations и разметка)
  decide    - нужно ли переобучение (дрифт, объём новых данных, ручной запуск)
  train     - обучение кандидата, экспорт в ONNX и проверка конвертации
  evaluate  - кандидат против champion на отложенной части последних недель

Результат каждого шага - JSON в <work>/runs/<дата>, его читает следующий шаг.
"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from src.data.columns import FEATURE_COLS, TARGET

MIN_BATCH_ROWS = 100


def load_params(path):
    with open(path) as f:
        return yaml.safe_load(f)


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def read_json(path):
    with open(path) as f:
        return json.load(f)


def batch_path(cfg, ds):
    return Path(cfg["incoming_dir"]) / f"{ds}.csv"


def validate(args, params):
    from src.data.validation import validate_dataframe

    df = pd.read_csv(batch_path(params["retrain"], args.ds))
    ok, failed = validate_dataframe(df[FEATURE_COLS], with_target=False, with_id=False)
    problems = [f"{x['expectation']} {x['kwargs']}" for x in failed]
    if len(df) < MIN_BATCH_ROWS:
        problems.append(f"в батче {len(df)} строк, нужно хотя бы {MIN_BATCH_ROWS}")
    if TARGET not in df or not df[TARGET].isin([0, 1]).all():
        problems.append("нет разметки 0/1 в колонке target")
    result = {"batch": args.ds, "rows": len(df), "success": not problems}
    result["problems"] = problems
    write_json(args.run_dir / "validation.json", result)
    print(json.dumps(result, ensure_ascii=False))
    if problems:
        sys.exit(1)


def decide(args, params):
    from src.retraining.dataset import count_new_rows
    from src.retraining.triggers import decide as decide_retrain

    cfg = params["retrain"]
    champion = read_json(args.champion_dir / "champion.json")
    trained_until = champion.get("trained_until")
    after = date.fromisoformat(trained_until) if trained_until else None
    new_rows = count_new_rows(cfg["incoming_dir"], after, date.fromisoformat(args.ds))
    drift = read_json(args.run_dir / "drift" / f"{args.ds}.json")
    retrain, reasons = decide_retrain(drift, new_rows, cfg, force=args.force)
    result = {
        "batch": args.ds,
        "champion": champion["model_version"],
        "drift_status": drift["status"],
        "new_rows_since_champion": new_rows,
        "retrain": retrain,
        "reasons": reasons,
    }
    write_json(args.run_dir / "decision.json", result)
    print(json.dumps(result, ensure_ascii=False))


def train(args, params):
    import joblib
    import torch

    from src.models.metrics import find_best_threshold
    from src.models.nn import (
        create_nn_preprocessor,
        predict_proba,
        to_matrix,
        train_mlp,
    )
    from src.models.onnx_conversion import PipelineModel, export_onnx, quantize
    from src.models.validate_onnx import FP32_MAX_DIFF, INT8_MAX_AUC_DROP, onnx_proba
    from src.retraining.dataset import training_set

    cfg, nn_cfg = params["retrain"], params["nn"]
    out = args.run_dir / "candidate"
    out.mkdir(parents=True, exist_ok=True)
    base = pd.read_csv(params["monitoring"]["reference"])
    fit, val, reference, n_new = training_set(
        base,
        cfg["incoming_dir"],
        date.fromisoformat(args.ds),
        cfg,
        nn_cfg["val_size"],
        nn_cfg["random_state"],
    )

    pre = create_nn_preprocessor(nn_cfg["log_amounts"]).fit(fit[FEATURE_COLS])
    X_fit, X_val = to_matrix(pre, fit), to_matrix(pre, val)
    y_fit, y_val = (d[TARGET].to_numpy(np.float32) for d in (fit, val))
    model, history = train_mlp(X_fit, y_fit, X_val, y_val, nn_cfg)
    val_proba = predict_proba(model, X_val)
    threshold = find_best_threshold(y_val, val_proba)

    joblib.dump(pre, out / "preprocessor.pkl")
    torch.save(model.state_dict(), out / "mlp.pt")
    history.to_csv(out / "history.csv", index=False)
    reference.to_csv(out / "reference.csv", index=False)
    export_onnx(PipelineModel(pre, model), len(FEATURE_COLS), out / "pipeline.onnx")
    quantize(out / "pipeline.onnx", out / "pipeline_int8.onnx")

    # те же допуски, что у validate_onnx для основной модели
    from sklearn.metrics import roc_auc_score

    raw = val[FEATURE_COLS].to_numpy(np.float32)
    fp32 = onnx_proba(out / "pipeline.onnx", raw).ravel()
    int8 = onnx_proba(out / "pipeline_int8.onnx", raw).ravel()
    auc_fp32, auc_int8 = roc_auc_score(y_val, fp32), roc_auc_score(y_val, int8)
    checks = {
        "fp32_max_abs_diff": float(np.abs(fp32 - val_proba).max()),
        "int8_auc_drop": round(float(auc_fp32 - auc_int8), 5),
    }
    checks["fp32_matches_pytorch"] = checks["fp32_max_abs_diff"] <= FP32_MAX_DIFF
    checks["int8_auc_drop_ok"] = checks["int8_auc_drop"] <= INT8_MAX_AUC_DROP

    meta = {
        "model_name": "mlp",
        "n_features": int(X_fit.shape[1]),
        "hidden": nn_cfg["hidden"],
        "dropout": nn_cfg["dropout"],
        "threshold": threshold,
        "best_epoch": int(history.loc[history["val_auc"].idxmax(), "epoch"]),
        "features": FEATURE_COLS,
        "trained_until": args.ds,
    }
    write_json(out / "meta.json", meta)
    result = {
        "batch": args.ds,
        "fit_rows": len(fit),
        "val_rows": len(val),
        "new_rows": n_new,
        "epochs": len(history),
        "val_roc_auc": round(float(history["val_auc"].max()), 4),
        "threshold": round(threshold, 4),
        "checks": checks,
    }
    write_json(out / "train.json", result)
    print(json.dumps(result, ensure_ascii=False))
    if not (checks["fp32_matches_pytorch"] and checks["int8_auc_drop_ok"]):
        sys.exit("Конвертация кандидата в ONNX не прошла проверку")


def evaluate(args, params):
    from sklearn.metrics import roc_auc_score

    from src.models.metrics import bootstrap_auc_diff
    from src.monitoring.scoring import LocalScorer
    from src.retraining.dataset import holdout_set

    cfg = params["retrain"]
    holdout, weeks = holdout_set(cfg["incoming_dir"], date.fromisoformat(args.ds), cfg)
    candidate_dir = args.run_dir / "candidate"
    champion = LocalScorer(
        args.champion_dir / "pipeline.onnx", args.champion_dir / "meta.json"
    )
    candidate = LocalScorer(
        candidate_dir / "pipeline.onnx", candidate_dir / "meta.json"
    )
    y = holdout[TARGET].to_numpy()
    p_a, p_b = champion.predict_proba(holdout), candidate.predict_proba(holdout)
    auc_a, auc_b = roc_auc_score(y, p_a), roc_auc_score(y, p_b)
    rng = np.random.default_rng(cfg["seed"])
    ci = bootstrap_auc_diff(y, p_a, y, p_b, cfg["bootstrap"], rng, paired=True)
    train_checks = read_json(candidate_dir / "train.json")["checks"]

    gates = {
        "onnx_checks": bool(
            train_checks["fp32_matches_pytorch"] and train_checks["int8_auc_drop_ok"]
        ),
        "min_auc": bool(auc_b >= cfg["min_auc"]),
        "better_than_champion": bool(ci[0] > 0),
    }
    result = {
        "batch": args.ds,
        "holdout_weeks": weeks,
        "holdout_rows": len(holdout),
        "champion": champion.model_version,
        "champion_roc_auc": round(auc_a, 4),
        "candidate_roc_auc": round(auc_b, 4),
        "auc_diff": round(auc_b - auc_a, 4),
        "auc_diff_ci95": ci,
        "gates": gates,
        "passed": all(gates.values()),
    }
    write_json(args.run_dir / "evaluation.json", result)
    print(json.dumps(result, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=["validate", "decide", "train", "evaluate"])
    parser.add_argument("--ds", required=True, help="дата недели, как в имени батча")
    parser.add_argument("--work-dir", type=Path, default=Path("airflow/work"))
    parser.add_argument("--params", default="params.yaml")
    parser.add_argument(
        "--force", action="store_true", help="переобучить в любом случае"
    )
    args = parser.parse_args()
    args.run_dir = args.work_dir / "runs" / args.ds
    args.champion_dir = args.work_dir / "champion"
    params = load_params(args.params)
    {"validate": validate, "decide": decide, "train": train, "evaluate": evaluate}[
        args.step
    ](args, params)


if __name__ == "__main__":
    main()
