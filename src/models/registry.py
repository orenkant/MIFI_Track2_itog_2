"""Версии ONNX-модели в MLflow Model Registry и перевод алиаса champion по итогам A/B.

register - pipeline.onnx и pipeline_int8.onnx как версии одной модели: champion - то,
что сейчас в образе API, challenger - кандидат.
promote - по отчёту A/B или shadow (src/monitoring/ab_test.py): если B не хуже A
по ROC-AUC и в чём-то лучше (ROC-AUC или p95 задержки на 10%), champion переходит
на B, прошлый champion получает алиас previous.
"""

import argparse
import json
import os

import yaml

from src.monitoring.scoring import file_md5

NAME = "CreditDefaultMLP"
# имя версии совпадает с MODEL_VERSION образа API: по нему связываю реестр и метрики
VARIANTS = {
    "mlp-v1": "models/nn/pipeline.onnx",
    "mlp-v1-int8": "models/nn/pipeline_int8.onnx",
}


def client(params_path):
    import mlflow

    with open(params_path) as f:
        cfg = yaml.safe_load(f)["train"]["mlflow"]
    mlflow.set_tracking_uri(os.getenv("MLFLOW_TRACKING_URI", cfg["tracking_uri"]))
    mlflow.set_experiment(cfg["experiment_name"])
    return mlflow, mlflow.MlflowClient()


def versions_by_label(mc):
    return {
        v.tags.get("model_version"): v
        for v in mc.search_model_versions(f"name='{NAME}'")
    }


def register(args):
    import onnx

    mlflow, mc = client(args.params)
    with open("reports/nn_mlflow_run.json") as f:
        run_id = json.load(f)["mlflow_run_id"]
    with open("reports/onnx_validation.json") as f:
        validation = json.load(f)["models"]
    existing = versions_by_label(mc)

    for label, path in VARIANTS.items():
        md5 = file_md5(path)
        if label in existing and existing[label].tags.get("md5") == md5:
            print(f"{label}: уже есть версия {existing[label].version}")
            continue
        # модель кладу в run обучения: метрики и артефакты сети лежат там же
        with mlflow.start_run(run_id=run_id):
            info = mlflow.onnx.log_model(
                onnx.load(path),
                name=label.replace("-", "_"),
                registered_model_name=NAME,
            )
        version = str(info.registered_model_version)
        stats = validation["pipeline_int8" if "int8" in label else "pipeline_fp32"]
        for key, value in {
            "model_version": label,
            "md5": md5,
            "path": path,
            "roc_auc": stats["roc_auc"],
            "size_kb": stats["size_kb"],
        }.items():
            mc.set_model_version_tag(NAME, version, key, str(value))
        print(f"{label}: версия {version}, md5 {md5}")

    current = versions_by_label(mc)
    aliases = mc.get_registered_model(NAME).aliases
    if "champion" not in aliases:
        mc.set_registered_model_alias(NAME, "champion", current["mlp-v1"].version)
    if "challenger" not in aliases:
        mc.set_registered_model_alias(
            NAME, "challenger", current["mlp-v1-int8"].version
        )
    show(args)


def gain(report):
    """В чём B лучше A; пустая строка - ни в чём."""
    if report["auc_diff_ci95"][0] > 0:
        return f"ROC-AUC выше на {report['auc_diff']}"
    if report["mode"] == "ab":
        p95_a, p95_b = report["a"]["latency_p95_ms"], report["b"]["latency_p95_ms"]
    else:
        p95_a, p95_b = report["server_p95_ms_a"], report["server_p95_ms_b"]
    if p95_b < 0.9 * p95_a:
        return f"p95 задержки {p95_b} мс против {p95_a} мс"
    return ""


def promote(args):
    _, mc = client(args.params)
    with open(args.report) as f:
        report = json.load(f)
    current = versions_by_label(mc)
    candidate = current[report["version_b"]]
    result = {
        f"{report['mode']}_verdict": report["verdict"],
        f"{report['mode']}_auc_diff_ci95": report["auc_diff_ci95"],
    }
    for key, value in result.items():
        mc.set_model_version_tag(NAME, candidate.version, key, str(value))

    if not report["b_not_worse"]:
        print(f"{report['version_b']} остаётся challenger: {report['verdict']}")
        return
    reason = gain(report)
    if not reason:
        print(f"{report['version_b']} не хуже, но и не лучше A: остаётся challenger")
        return
    print(f"{report['version_b']} лучше A: {reason}")
    champion = mc.get_model_version_by_alias(NAME, "champion")
    if champion.version != candidate.version:
        mc.set_registered_model_alias(NAME, "previous", champion.version)
        mc.set_registered_model_alias(NAME, "champion", candidate.version)
        mc.delete_registered_model_alias(NAME, "challenger")
    print(f"champion: {report['version_b']} (версия {candidate.version})")
    show(args)


def show(args):
    _, mc = client(args.params)
    model = mc.get_registered_model(NAME)
    by_version = {}
    for alias, version in model.aliases.items():
        by_version.setdefault(version, []).append(alias)
    for v in sorted(
        mc.search_model_versions(f"name='{NAME}'"), key=lambda v: int(v.version)
    ):
        tags = v.tags
        print(
            f"v{v.version} {tags.get('model_version')} md5 {tags.get('md5')} "
            f"ROC-AUC {tags.get('roc_auc')} алиасы {by_version.get(v.version, [])}"
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--params", default="params.yaml")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("register").set_defaults(func=register)
    p = sub.add_parser("promote")
    p.add_argument("report", help="reports/ab_test.json или reports/shadow_test.json")
    p.set_defaults(func=promote)
    sub.add_parser("show").set_defaults(func=show)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
