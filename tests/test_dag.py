# Airflow ставлю отдельно (в CI свой venv по его constraints), иначе тест пропускаю
from pathlib import Path

import pytest

# airflow.sdk, а не airflow: каталог airflow/ в корне проекта импортируется как пакет
pytest.importorskip("airflow.sdk")

DAG_FILE = Path(__file__).parents[1] / "airflow" / "dags" / "credit_retrain.py"


@pytest.fixture(scope="module")
def dag():
    # импорт модуля напрямую: DagBag требует базу метаданных Airflow
    import importlib.util

    spec = importlib.util.spec_from_file_location("credit_retrain", DAG_FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.dag.validate()
    return module.dag


def test_schedule_and_limits(dag):
    assert dag.max_active_runs == 1
    assert dag.catchup is False
    assert "force" in dag.params


def test_order(dag):
    def down(task_id):
        return dag.get_task(task_id).downstream_task_ids

    assert down("wait_for_batch") == {"validate_batch", "fetch_champion"}
    assert down("decide") == {"need_retrain"}
    assert down("need_retrain") == {"train_candidate", "no_retrain"}
    assert down("train_candidate") == {"evaluate_candidate"}
    assert down("evaluate_candidate") == {"register_candidate"}
    assert dag.get_task("summary").upstream_task_ids == {
        "register_candidate",
        "no_retrain",
    }


def test_commands_use_task_venvs(dag):
    drift = dag.get_task("drift_report").bash_command
    assert drift.startswith("/opt/venvs/monitoring/bin/python")
    assert "{{ ds }}" in drift
    for task_id in [
        "validate_batch",
        "decide",
        "train_candidate",
        "evaluate_candidate",
    ]:
        command = dag.get_task(task_id).bash_command
        assert command.startswith("/opt/venvs/train/bin/python -m src.retraining.steps")
        assert "--ds {{ ds }}" in command
