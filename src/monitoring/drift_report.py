"""Отчёт Evidently по батчу новых клиентов: дрифт данных, дрифт предсказаний, качество.

Эталон - train, оценённый той же моделью. Если в батче есть разметка, считаю качество
и сдвиг калибровки (concept drift). Итог в JSON читает DAG переобучения.
"""

import argparse
import json
import sys
from datetime import date, datetime, time
from pathlib import Path

import pandas as pd
import yaml
from evidently import BinaryClassification, DataDefinition, Dataset, Report
from evidently.metrics import ValueDrift
from evidently.presets import ClassificationPreset, DataDriftPreset

from src.data.columns import FEATURE_COLS, PAY_STATUS_COLS, TARGET
from src.monitoring.scoring import ApiScorer, LocalScorer

CATEGORICAL = ["SEX", "EDUCATION", "MARRIAGE", *PAY_STATUS_COLS]
NUMERICAL = [c for c in FEATURE_COLS if c not in CATEGORICAL]
PROBA = "default_probability"
PREDICTION = "default_prediction"
PROJECT = "Credit scoring"


def add_predictions(df, scorer):
    df = df.copy()
    df[PROBA] = scorer.predict_proba(df)
    df[PREDICTION] = (df[PROBA] >= scorer.threshold).astype(int)
    return df


def to_dataset(df, with_target):
    definition = DataDefinition(
        numerical_columns=NUMERICAL + [PROBA],
        categorical_columns=CATEGORICAL
        + [PREDICTION]
        + ([TARGET] if with_target else []),
        classification=(
            [
                BinaryClassification(
                    target=TARGET,
                    prediction_labels=PREDICTION,
                    prediction_probas=PROBA,
                    pos_label=1,
                )
            ]
            if with_target
            else None
        ),
    )
    return Dataset.from_pandas(df, data_definition=definition)


def build_report(cfg, threshold, with_target):
    drift = {"method": cfg["drift_method"], "threshold": cfg["drift_threshold"]}
    metrics = [
        DataDriftPreset(
            columns=FEATURE_COLS,
            drift_share=cfg["min_drifted_features"] / len(FEATURE_COLS),
            **drift,
        ),
        ValueDrift(column=PROBA, **drift),
    ]
    if with_target:
        # порог модели, а не 0.5 по умолчанию
        metrics.append(ClassificationPreset(probas_threshold=threshold))
    return Report(metrics)


def metric_values(snapshot):
    """Значения метрик снапшота: {(тип, колонка): значение}."""
    values = {}
    for item in snapshot.dict()["metrics"]:
        kind = item["config"]["type"].rsplit(":", 1)[-1]
        values[(kind, item["config"].get("column"))] = item["value"]
    return values


def summarize(name, snapshot, current, reference, cfg, baseline, scorer):
    values = metric_values(snapshot)
    threshold = cfg["drift_threshold"]
    psi = {col: round(values[("ValueDrift", col)], 4) for col in FEATURE_COLS}
    drifted = [col for col, v in psi.items() if v >= threshold]
    # ниже порога, но уже заметно: повод присмотреться, не переобучать
    warning = [col for col, v in psi.items() if cfg["drift_warning"] <= v < threshold]
    drifted_count = values[("DriftedColumnsCount", None)]
    share = drifted_count["share"]
    proba_psi = values[("ValueDrift", PROBA)]

    data_drift = drifted_count["count"] >= cfg["min_drifted_features"]
    prediction_drift = proba_psi >= threshold
    summary = {
        "batch": name,
        "n": len(current),
        "model_version": scorer.model_version,
        "model_md5": scorer.model_md5,
        "data_drift": {
            "detected": bool(data_drift),
            "drifted_share": round(share, 3),
            "drifted_features": drifted,
            "warning_features": warning,
            "psi": psi,
        },
        "prediction_drift": {
            "detected": bool(prediction_drift),
            "psi": round(proba_psi, 4),
            "predicted_default_rate": round(float(current[PREDICTION].mean()), 4),
            "reference_rate": round(float(reference[PREDICTION].mean()), 4),
        },
        "quality": None,
        "performance_decay": False,
        "concept_drift": False,
    }

    if TARGET in current:
        # калибровку сравниваю с train: модель и там не идеально откалибрована
        gap_ref = reference[TARGET].mean() - reference[PROBA].mean()
        gap_cur = current[TARGET].mean() - current[PROBA].mean()
        auc = values[("RocAuc", None)]
        auc_drop = baseline["test_roc_auc"] - auc
        calibration_shift = gap_cur - gap_ref
        decay = auc_drop > cfg["max_auc_drop"]
        summary["quality"] = {
            "roc_auc": round(auc, 4),
            "baseline_roc_auc": baseline["test_roc_auc"],
            "auc_drop": round(auc_drop, 4),
            "recall": round(values[("Recall", None)], 4),
            "precision": round(values[("Precision", None)], 4),
            "actual_default_rate": round(float(current[TARGET].mean()), 4),
            "mean_probability": round(float(current[PROBA].mean()), 4),
            "calibration_shift": round(float(calibration_shift), 4),
        }
        summary["performance_decay"] = bool(decay)
        # признаки на месте, а модель ошибается: поменялась сама зависимость
        summary["concept_drift"] = bool(
            not data_drift
            and not prediction_drift
            and (decay or abs(calibration_shift) > cfg["max_calibration_gap"])
        )

    if summary["concept_drift"]:
        status = "concept_drift"
    elif data_drift:
        status = "data_drift"
    elif prediction_drift:
        status = "prediction_drift"
    elif summary["performance_decay"]:
        status = "performance_decay"
    else:
        status = "ok"
    summary["status"] = status
    summary["retrain_recommended"] = status != "ok"
    return summary


def batch_timestamp(path):
    """Дата недели из имени файла (2026-11-02.csv), иначе текущее время."""
    try:
        return datetime.combine(date.fromisoformat(Path(path).stem), time(12))
    except ValueError:
        return datetime.now()


def get_project(workspace):
    """Проект в workspace Evidently UI; при создании добавляю дашборд."""
    from src.monitoring.dashboard import add_panels

    for project in workspace.list_projects():
        if project.name == PROJECT:
            return project
    project = workspace.create_project(PROJECT)
    project.description = "Дрифт и качество PD-модели по недельным батчам"
    add_panels(project)
    project.save()
    return project


def replace_run(workspace, project, snapshot, name):
    """Повторный прогон батча заменяет его снапшот, а не добавляет второй."""
    for run_id in workspace.list_runs(project.id):
        if workspace.get_run(project.id, run_id).name == name:
            workspace.delete_run(project.id, run_id)
    workspace.add_run(project.id, snapshot, name=name)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("batches", nargs="+", help="CSV с новыми клиентами")
    parser.add_argument("--params", default="params.yaml")
    parser.add_argument("--baseline", default="metrics_nn.json")
    # по умолчанию модель из DVC; DAG переобучения передаёт текущий champion
    parser.add_argument("--model", default="models/nn/pipeline.onnx")
    parser.add_argument("--meta", default="models/nn/meta.json")
    parser.add_argument("--reference", help="эталон, по умолчанию из params.yaml")
    parser.add_argument("--out-dir", default="reports/drift")
    parser.add_argument("--workspace", help="каталог workspace Evidently UI")
    parser.add_argument("--api-url", help="оценивать через API, а не локальной моделью")
    parser.add_argument("--api-key", default="")
    parser.add_argument("--no-html", action="store_true")
    parser.add_argument(
        "--fail-on-drift", action="store_true", help="код 1, если нужен retrain"
    )
    args = parser.parse_args()

    with open(args.params) as f:
        cfg = yaml.safe_load(f)["monitoring"]
    with open(args.baseline) as f:
        baseline = json.load(f)

    if args.api_url:
        scorer = ApiScorer(args.api_url, args.api_key)
    else:
        scorer = LocalScorer(args.model, args.meta)
    reference = add_predictions(pd.read_csv(args.reference or cfg["reference"]), scorer)

    workspace = project = None
    if args.workspace:
        from evidently.ui.workspace import Workspace

        workspace = Workspace.create(args.workspace)
        project = get_project(workspace)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    summaries = []
    for path in args.batches:
        name = Path(path).stem
        current = add_predictions(pd.read_csv(path), scorer)
        with_target = TARGET in current
        report = build_report(cfg, scorer.threshold, with_target)
        snapshot = report.run(
            to_dataset(current, with_target),
            to_dataset(reference, with_target),
            timestamp=batch_timestamp(path),
            name=name,
        )
        summary = summarize(name, snapshot, current, reference, cfg, baseline, scorer)
        summaries.append(summary)

        with open(out_dir / f"{name}.json", "w") as f:
            json.dump(summary, f, indent=2, ensure_ascii=False)
        if not args.no_html:
            snapshot.save_html(str(out_dir / f"{name}.html"))
        if workspace is not None:
            replace_run(workspace, project, snapshot, name)

        quality = summary["quality"] or {}
        print(
            f"{name}: дрифт признаков {summary['data_drift']['drifted_share']:.0%} "
            f"{summary['data_drift']['drifted_features']}, "
            f"на грани {summary['data_drift']['warning_features']}, "
            f"PSI вероятности {summary['prediction_drift']['psi']}, "
            f"ROC-AUC {quality.get('roc_auc', '-')}, "
            f"сдвиг калибровки {quality.get('calibration_shift', '-')} "
            f"-> {summary['status']}"
        )

    if args.fail_on_drift and any(s["retrain_recommended"] for s in summaries):
        sys.exit(1)


if __name__ == "__main__":
    main()
