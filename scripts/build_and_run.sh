#!/usr/bin/env bash
# Сборка образов API и frontend и локальный запуск через docker compose
set -euo pipefail

cd "$(dirname "$0")/.."

ADC="${GOOGLE_APPLICATION_CREDENTIALS:-$HOME/.config/gcloud/application_default_credentials.json}"
if [[ ! -f "$ADC" ]]; then
    echo "Нет учётных данных GCP для dvc pull: gcloud auth application-default login"
    exit 1
fi

docker compose build
docker compose up -d

echo "Жду запуска API..."
for _ in $(seq 1 60); do
    if curl -sf "http://localhost:8000/ready" >/dev/null; then
        echo "API: http://localhost:8000/docs, frontend: http://localhost:8501"
        echo "Проверочный запрос к /predict:"
        curl -s -X POST "http://localhost:8000/predict" \
            -H "Content-Type: application/json" \
            -d @scripts/sample_request.json
        echo
        echo "Остановить: docker compose down"
        exit 0
    fi
    sleep 1
done

echo "API не ответил, логи:"
docker compose logs api
exit 1
