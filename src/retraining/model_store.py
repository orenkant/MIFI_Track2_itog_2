"""Модели DAG в MLflow Model Registry: текущий champion и регистрация кандидатов.

fetch     - скачать champion в <work>/champion. Если реестр пуст, первой версией
            (mlp-v1) регистрирую модель из DVC, эталон для неё - train
register  - записать кандидата в реестр с алиасом challenger и итогами проверки;
            если проверка пройдена, кандидат становится champion, прошлый - previous
"""

import argparse
import json
import os
import shutil
from pathlib import Path

import mlflow
import onnx
import yaml
from mlflow import MlflowClient

EXPERIMENT = "credit_retrain"
FILES = "files"
CHAMPION_FILES = ["pipeline.onnx", "pipeline_int8.onnx", "meta.json", "reference.csv"]


def label(version):
    """Имя версии как MODEL_VERSION образа API."""
    return f"mlp-v{version}"


def log_version(name, files_dir, tags, metrics=None, params=None, run_name=None):
    """Run с файлами модели и новая версия в реестре; возвращает номер версии."""
    mlflow.set_experiment(EXPERIMENT)
    with mlflow.start_run(run_name=run_name):
        if params:
            mlflow.log_params(params)
        if metrics:
            mlflow.log_metrics(metrics)
        mlflow.log_artifacts(str(files_dir), artifact_path=FILES)
        info = mlflow.onnx.log_model(
            onnx.load(str(Path(files_dir) / "pipeline.onnx")),
            name="model",
            registered_model_name=name,
        )
    version = str(info.registered_model_version)
    client = MlflowClient()
    for key, value in {**tags, "model_version": label(version)}.items():
        client.set_model_version_tag(name, version, key, str(value))
    return version


def bootstrap(name, params, tmp_dir):
    """Первая версия реестра - модель из DVC, которая сейчас в образе API."""
    tmp_dir = Path(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    for file in ["pipeline.onnx", "pipeline_int8.onnx", "meta.json"]:
        shutil.copy(Path("models/nn") / file, tmp_dir / file)
    shutil.copy(params["monitoring"]["reference"], tmp_dir / "reference.csv")
    with open("metrics_nn.json") as f:
        test_auc = json.load(f)["test_roc_auc"]
    version = log_version(
        name,
        tmp_dir,
        {"trained_until": "", "trigger": "исходная модель из DVC"},
        metrics={"holdout_roc_auc": test_auc},
        run_name="initial",
    )
    MlflowClient().set_registered_model_alias(name, "champion", version)
    shutil.rmtree(tmp_dir)
    print(f"Реестр был пуст: {label(version)} из DVC стала champion")


def fetch(args, params):
    name = params["retrain"]["model_name"]
    client = MlflowClient()
    if not client.search_registered_models(f"name='{name}'"):
        bootstrap(name, params, args.work_dir / "bootstrap")
    version = client.get_model_version_by_alias(name, "champion")
    out = args.work_dir / "champion"
    shutil.rmtree(out, ignore_errors=True)
    tmp = args.work_dir / "champion-download"
    shutil.rmtree(tmp, ignore_errors=True)
    mlflow.artifacts.download_artifacts(
        run_id=version.run_id, artifact_path=FILES, dst_path=str(tmp)
    )
    shutil.move(str(tmp / FILES), str(out))
    tmp.rmdir()

    run = client.get_run(version.run_id)
    meta_path = out / "meta.json"
    meta = json.loads(meta_path.read_text())
    meta["model_version"] = version.tags["model_version"]
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False))
    # базовое качество для отчёта дрифта (ключ как в metrics_nn.json)
    baseline = {"test_roc_auc": run.data.metrics["holdout_roc_auc"]}
    (out / "metrics.json").write_text(json.dumps(baseline))
    info = {
        "version": version.version,
        "model_version": version.tags["model_version"],
        "trained_until": version.tags.get("trained_until", ""),
        "holdout_roc_auc": baseline["test_roc_auc"],
    }
    (out / "champion.json").write_text(json.dumps(info, ensure_ascii=False))
    missing = [f for f in CHAMPION_FILES if not (out / f).exists()]
    if missing:
        raise SystemExit(f"У champion нет файлов: {missing}")
    print(json.dumps(info, ensure_ascii=False))


def register(args, params):
    name = params["retrain"]["model_name"]
    run_dir = args.work_dir / "runs" / args.ds
    candidate = run_dir / "candidate"
    evaluation = json.loads((run_dir / "evaluation.json").read_text())
    decision = json.loads((run_dir / "decision.json").read_text())
    train = json.loads((candidate / "train.json").read_text())

    version = log_version(
        name,
        candidate,
        {
            "trained_until": args.ds,
            "trigger": "; ".join(decision["reasons"]),
            "compared_with": evaluation["champion"],
            "auc_diff_ci95": evaluation["auc_diff_ci95"],
            "passed": evaluation["passed"],
        },
        metrics={
            "holdout_roc_auc": evaluation["candidate_roc_auc"],
            "champion_holdout_roc_auc": evaluation["champion_roc_auc"],
            "val_roc_auc": train["val_roc_auc"],
            "fit_rows": train["fit_rows"],
        },
        params={"batch": args.ds, **{k: v for k, v in params["retrain"].items()}},
        run_name=f"retrain-{args.ds}",
    )
    client = MlflowClient()
    client.set_registered_model_alias(name, "challenger", version)
    result = {"batch": args.ds, "version": label(version), "promoted": False}
    if evaluation["passed"]:
        previous = client.get_model_version_by_alias(name, "champion").version
        client.set_registered_model_alias(name, "previous", previous)
        client.set_registered_model_alias(name, "champion", version)
        client.delete_registered_model_alias(name, "challenger")
        result.update(promoted=True, previous=label(previous))
        print(f"{label(version)} стала champion вместо {label(previous)}")
    else:
        failed = [k for k, ok in evaluation["gates"].items() if not ok]
        result["failed_gates"] = failed
        print(f"{label(version)} осталась challenger, не прошла: {failed}")
    (run_dir / "registered.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=["fetch", "register"])
    parser.add_argument("--ds", help="дата недели (для register)")
    parser.add_argument("--work-dir", type=Path, default=Path("airflow/work"))
    parser.add_argument("--params", default="params.yaml")
    args = parser.parse_args()
    with open(args.params) as f:
        params = yaml.safe_load(f)
    mlflow.set_tracking_uri(
        os.getenv("MLFLOW_TRACKING_URI", params["train"]["mlflow"]["tracking_uri"])
    )
    {"fetch": fetch, "register": register}[args.step](args, params)


if __name__ == "__main__":
    main()
