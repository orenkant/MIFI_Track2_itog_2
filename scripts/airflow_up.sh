#!/usr/bin/env bash
# Airflow, MLflow и Evidently UI для DAG переобучения (airflow/docker-compose.yml).
# Ключи Airflow и пароль Postgres создаются один раз в airflow/.env (в git его нет).
# Нужны модель из DVC (models/nn) и батчи недель (python -m src.monitoring.simulate).
set -euo pipefail

cd "$(dirname "$0")/.."
ENV_FILE=airflow/.env

for f in models/nn/pipeline.onnx models/nn/pipeline_int8.onnx data/processed/train.csv; do
    [[ -f "$f" ]] || { echo "Нет $f: dvc pull или dvc repro"; exit 1; }
done
if ! ls data/incoming/*.csv >/dev/null 2>&1; then
    echo "Нет батчей в data/incoming: python -m src.monitoring.simulate"
    exit 1
fi

if [[ ! -f "$ENV_FILE" ]]; then
    umask 077
    {
        echo "AIRFLOW_UID=$(id -u)"
        echo "POSTGRES_PASSWORD=$(openssl rand -hex 16)"
        echo "AIRFLOW__API_AUTH__JWT_SECRET=$(openssl rand -hex 32)"
        echo "AIRFLOW__CORE__FERNET_KEY=$(openssl rand -base64 32 | tr '+/' '-_')"
    } >"$ENV_FILE"
    echo "Создан $ENV_FILE"
fi
# каталоги томов создаю заранее, иначе Docker создаст их от root
mkdir -p airflow/work/mlflow airflow/work/evidently airflow/logs

docker compose -f airflow/docker-compose.yml --env-file "$ENV_FILE" up -d --build --wait

echo "Airflow:      http://localhost:8081"
echo "MLflow:       http://localhost:5000"
echo "Evidently UI: http://localhost:8002"
# backfill не идёт по DAG на паузе; max-active-runs 1 - недели строго по очереди,
# окно до 12-08, потому что запуск недели в 06:00 понедельника
echo "Шесть недель подряд:"
echo "  docker compose -f airflow/docker-compose.yml --env-file $ENV_FILE exec airflow-scheduler airflow dags unpause credit_scoring_retrain"
echo "  docker compose -f airflow/docker-compose.yml --env-file $ENV_FILE exec airflow-scheduler \\"
echo "    airflow backfill create --dag-id credit_scoring_retrain --from-date 2026-11-02 --to-date 2026-12-08 --max-active-runs 1"
