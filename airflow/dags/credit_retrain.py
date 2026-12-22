"""Еженедельное переобучение PD-модели по данным и дрифту.

Каждый понедельник ждёт батч недели data/incoming/<дата>.csv, проверяет его,
строит отчёт дрифта текущей моделью (champion из MLflow) и решает, нужно ли
переобучение: дрифт или концепт-дрифт по отчёту, накопилось достаточно новых
размеченных строк или запуск с force. Кандидат проходит проверку ONNX
и сравнение с champion на отложенной части последних недель; в реестр он
попадает в любом случае, champion становится только при успехе.

Логика шагов - в src/retraining и src/monitoring, здесь только порядок.
"""

import json
from datetime import datetime, timedelta
from pathlib import Path

from airflow.providers.standard.operators.bash import BashOperator
from airflow.providers.standard.operators.empty import EmptyOperator
from airflow.providers.standard.sensors.filesystem import FileSensor
from airflow.sdk import DAG, Param, task

PROJECT = "/opt/airflow/project"
WORK = "/opt/airflow/work"
RUN = WORK + "/runs/{{ ds }}"
TRAIN = "/opt/venvs/train/bin/python"
MONITORING = "/opt/venvs/monitoring/bin/python"
CHAMPION = WORK + "/champion"


def steps(step):
    return f"{TRAIN} -m src.retraining.steps {step} --ds {{{{ ds }}}} --work-dir {WORK}"


def store(step):
    return f"{TRAIN} -m src.retraining.model_store {step} --work-dir {WORK}"


def bash(task_id, command, **kwargs):
    return BashOperator(
        task_id=task_id, bash_command=command, cwd=PROJECT, append_env=True, **kwargs
    )


with DAG(
    dag_id="credit_scoring_retrain",
    description="Дрифт и переобучение PD-модели по недельным батчам",
    schedule="0 6 * * 1",
    start_date=datetime(2026, 11, 2),
    catchup=False,
    # рабочий каталог champion общий, поэтому недели идут строго по очереди
    max_active_runs=1,
    default_args={"retries": 1, "retry_delay": timedelta(minutes=1)},
    params={"force": Param(False, type="boolean", description="переобучить всегда")},
    tags=["credit-scoring"],
) as dag:
    # батча нет за сутки - неделя пропускается, а не падает
    wait_for_batch = FileSensor(
        task_id="wait_for_batch",
        filepath="data/incoming/{{ ds }}.csv",
        fs_conn_id="fs_default",
        mode="reschedule",
        poke_interval=300,
        timeout=24 * 3600,
        soft_fail=True,
        retries=0,
    )
    validate_batch = bash("validate_batch", steps("validate"), retries=0)
    fetch_champion = bash("fetch_champion", store("fetch"))
    drift_report = bash(
        "drift_report",
        f"{MONITORING} -m src.monitoring.drift_report data/incoming/{{{{ ds }}}}.csv"
        f" --out-dir {RUN}/drift --workspace {WORK}/evidently"
        f" --model {CHAMPION}/pipeline.onnx --meta {CHAMPION}/meta.json"
        f" --reference {CHAMPION}/reference.csv --baseline {CHAMPION}/metrics.json",
    )
    decide = bash(
        "decide",
        steps("decide") + "{% if params.force %} --force{% endif %}",
    )

    @task.branch
    def need_retrain(ds=None):
        decision = json.loads(Path(f"{WORK}/runs/{ds}/decision.json").read_text())
        return "train_candidate" if decision["retrain"] else "no_retrain"

    train_candidate = bash("train_candidate", steps("train"))
    evaluate_candidate = bash("evaluate_candidate", steps("evaluate"))
    register_candidate = bash(
        "register_candidate", store("register") + " --ds {{ ds }}"
    )
    no_retrain = EmptyOperator(task_id="no_retrain")

    @task(trigger_rule="none_failed_min_one_success")
    def summary(ds=None):
        """Итог недели одной строкой JSON: его видно в логе и в runs/<дата>."""
        run = Path(f"{WORK}/runs/{ds}")

        def load(name):
            path = run / name
            return json.loads(path.read_text()) if path.exists() else {}

        drift, decision = load(f"drift/{ds}.json"), load("decision.json")
        evaluation, registered = load("evaluation.json"), load("registered.json")
        result = {
            "batch": ds,
            "champion_before": decision.get("champion"),
            "drift_status": drift.get("status"),
            "batch_roc_auc": (drift.get("quality") or {}).get("roc_auc"),
            "retrain": decision.get("retrain"),
            "reasons": decision.get("reasons"),
            "candidate": registered.get("version"),
            "champion_roc_auc": evaluation.get("champion_roc_auc"),
            "candidate_roc_auc": evaluation.get("candidate_roc_auc"),
            "auc_diff_ci95": evaluation.get("auc_diff_ci95"),
            "promoted": registered.get("promoted", False),
        }
        (run / "summary.json").write_text(json.dumps(result, ensure_ascii=False))
        print(json.dumps(result, ensure_ascii=False))

    branch = need_retrain()
    wait_for_batch >> [validate_batch, fetch_champion] >> drift_report >> decide
    decide >> branch >> [train_candidate, no_retrain]
    train_candidate >> evaluate_candidate >> register_candidate
    [register_candidate, no_retrain] >> summary()
